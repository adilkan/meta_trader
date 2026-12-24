"""Контрольные точки демоисполнения. Каталог проекта принадлежит одному исполнителю."""
import hashlib
import json
import sqlite3
from contextlib import closing
from decimal import Decimal as D

from strategy import FIRST_LOT, GRID_CELLS, MAX_ENTRIES
from trading_rules import CYCLES, MAX_LOSS, MAX_LOT, MAX_SPREAD, MAX_TOTAL, require
from .core import ConnectionLost
from .quotes import decimal


class Journal:
    """Каждая запись атомарна, устаревший экземпляр не может затереть новую запись."""
    def __init__(self, path, account, symbol):
        self.path = path
        self.identity = dict(version=1, login=account.login, server=account.server, symbol=symbol,
                             limits=list(map(str, (CYCLES, MAX_ENTRIES, FIRST_LOT, MAX_LOT,
                                                   MAX_TOTAL, MAX_LOSS, MAX_SPREAD, GRID_CELLS))))
        self.revision = 0

    def load(self):
        if not self.path.exists():
            return None
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT id, body, digest FROM checkpoints ORDER BY id DESC LIMIT 1").fetchone()
        require(row is not None, "Пустой журнал восстановления")
        self.revision, body, digest = row
        require(hashlib.sha256(body.encode()).digest() == digest, "Повреждена контрольная точка")
        identity, state = json.loads(body)
        require(identity == self.identity, "Счёт, инструмент или лимиты журнала изменились")
        return state

    def save(self, state):
        body = json.dumps([self.identity, state], allow_nan=False)
        digest = hashlib.sha256(body.encode()).digest()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("PRAGMA synchronous=FULL")
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS checkpoints (id INTEGER PRIMARY KEY, body TEXT, digest BLOB)")
            current, = db.execute("SELECT coalesce(max(id), 0) FROM checkpoints").fetchone()
            require(current == self.revision, "Журнал изменён другим процессом")
            db.execute("INSERT INTO checkpoints VALUES (?, ?, ?)", (current + 1, body, digest))
        self.revision += 1


def leg_of(p):
    return dict(ticket=p.ticket, identifier=p.identifier, side=p.type,
                price=p.price_open, volume=p.volume, exit_order=None)


def legacy_state(directory, name, symbol):
    """Старый XauGrid JSONL без незавершённых запросов. Далее обязательна сверка в MT5."""
    require(name and all(c.isalnum() or c in "-_" for c in name), "Неверное имя журнала")
    with (directory / (name + ".jsonl")).open(encoding="utf-8-sig") as stream:
        rows = [json.loads(line) for line in stream]
    require(len(rows) >= 5 and rows[0]["action"] == "START" and rows[-1]["action"] == "HALT"
            and rows[-1]["reason"] == "MT5 не подтвердил выбранный демосчёт",
            "Ожидается старый журнал остановки при потере счёта")
    first = rows[0]
    magic = first["magic"]
    require(first["grid_mode"] == "XauGrid M1" and first["cells"] == GRID_CELLS
            and first["cycles"] == CYCLES and D(first["max_loss"]) == MAX_LOSS
            and D(first["max_spread"]) == MAX_SPREAD, "Другие условия старого теста")
    cycle, total, legs = 1, D(0), []
    step = None
    blocked = False
    for r in rows[1:-1]:
        action = r["action"]
        require(r["magic"] == magic and r["cycle"] == cycle and cycle <= CYCLES,
                "Нарушена последовательность старого теста")
        if action == "CLOSE":
            require(D(r["realized"]) > -MAX_LOSS and D(r["total"]) == total + D(r["realized"]),
                    "Неверный итог старой серии")
            cycle, total, legs, blocked = cycle + 1, D(r["total"]), [], False
        elif action in ("BUY", "SELL"):
            step = D(r["step"])
            require(step == D(r["grid_cell"]) * GRID_CELLS, "Неверный шаг старого журнала")
            legs.append(dict(ticket=r["ticket"], identifier=r["ticket"], side=int(action == "SELL"),
                             price=r["price"], volume=r["lots"], exit_order=None))
        elif action == "MARGIN_LIMIT":
            blocked = True
        else:
            require(action in ("REQUEST", "REPLY", "MARK", "WAIT_GRID", "DISCONNECTED",
                               "SKIP_CHANGED_QUOTE", "SKIP_CHANGED_GRID"), "Неизвестное событие журнала")
    require(legs and cycle <= CYCLES, "Нет открытой серии в старом журнале")
    events = [r for r in rows[1:-1] if r["cycle"] == cycle and
              r["action"] in ("REQUEST", "REPLY", "BUY", "SELL")]
    require(len(events) == 3 * len(legs), "В старом журнале есть неподтверждённые запросы")
    for i, leg in enumerate(legs):
        request, reply, entry = events[3*i:3*i+3]
        require(request["action"] == "REQUEST" and reply["action"] == "REPLY"
                and entry["action"] in ("BUY", "SELL"), "Нет подтверждения старого входа")
        req = request["request"]
        require("position" not in req and req["magic"] == magic and req["symbol"] == symbol
                and req["type"] == leg["side"] and reply["retcode"] == 10009
                and reply["order"] == leg["ticket"] and req["volume"] == reply["volume"] == leg["volume"],
                "Запрос не совпал с исполнением")
    return dict(magic=magic, cycle=cycle, total=str(total), legs=legs, step=str(step),
                margin_blocked=blocked, closing=None, pending=None, finished=False)


def verify_history(mt, deals, leg, magic, symbol, *, closed, pending=None):
    """Для FOK проверяем полный вход и, если нужно, полный выход по одному ордеру."""
    if not deals:
        raise ConnectionLost("История позиции ещё недоступна")
    entries = [d for d in deals if d.entry == mt.DEAL_ENTRY_IN]
    exits = [d for d in deals if d.entry == mt.DEAL_ENTRY_OUT]
    require(not exits or closed, "В истории есть выход вне бота. Проверьте позицию в MT5")
    require(len(entries) + len(exits) == len(deals) and
            all(d.magic == magic and d.symbol == symbol and d.position_id == leg["identifier"]
                for d in deals), "В истории есть посторонние сделки")
    require(entries and all(d.order == leg["ticket"] and d.type == leg["side"] for d in entries)
            and sum(decimal(d.volume) for d in entries) == decimal(leg["volume"]),
            "История входа не совпадает с позицией")
    if closed:
        if not exits:
            raise ConnectionLost("Закрытие ещё не видно в истории")
        require(len({d.order for d in exits}) == 1 and all(d.type == 1 - leg["side"] for d in exits)
                and sum(decimal(d.volume) for d in exits) == decimal(leg["volume"])
                and (not leg["exit_order"] or exits[0].order == leg["exit_order"]),
                "Неполное или постороннее закрытие")
    if pending:
        fills = exits if closed else entries
        if pending.get("order"):
            require(all(d.order == pending["order"] for d in fills)
                    and any(d.ticket == pending["deal"] for d in fills), "Ответ MT5 не совпал с историей")
        else:
            require(all(d.comment == pending["tag"] for d in fills),
                    "Нет точного совпадения метки заявки")
    return exits[0].order if closed else None


def reconcile(bot, state):
    """Только чтение MT5. Никогда не воспроизводит незавершённый order_send."""
    mt = bot.mt
    bot.guard()
    require(not state["finished"] and 1 <= state["cycle"] <= CYCLES, "Тест уже завершён")
    bot.magic, bot.cycle = state["magic"], state["cycle"]
    bot.total = D(state["total"])
    bot.step = D(state["step"]) if state["step"] else None
    bot.margin_blocked = state["margin_blocked"]
    bot.closing, bot.legs = state["closing"], state["legs"]
    require(bot.closing in (None, "CLOSE", "STOP") and (not bot.closing or bot.legs),
            "Неверная фаза закрытия")
    pending = state["pending"]
    rows = mt.positions_get(symbol=bot.feed.symbol)
    orders = mt.orders_total()
    if rows is None or orders is None or orders < 0:
        raise ConnectionLost("Нет снимка позиций и ордеров")
    if orders and pending:
        raise ConnectionLost("Есть активные ордера, ожидается подтверждение")
    require(orders == 0, "Есть активные ордера, проверьте терминал")
    if bot.cycle == 1 and not bot.legs and not pending:
        require(mt.positions_total() == 0, "Перед первым входом счёт должен быть пуст")
    current = {p.ticket: p for p in rows if p.magic == bot.magic}
    if pending and not pending["position"]:
        require(not bot.closing and not bot.margin_blocked, "Вход заблокирован")
        known = {leg["ticket"] for leg in bot.legs}
        extra = [p for t, p in current.items() if t not in known]
        if not extra:
            raise ConnectionLost("Вход не подтверждён, повтор запрещён")
        require(len(extra) == 1, "Несколько неизвестных позиций")
        p = extra[0]
        require(p.type == pending["side"] and p.volume == pending["volume"],
                "Исполнение не совпало с заявкой")
        bot.legs.append(leg_of(p))
        bot.step = D(pending["cell"]) * GRID_CELLS
    elif pending:
        opened = [leg for leg in bot.legs if not leg["exit_order"]]
        require(bot.closing and opened and opened[-1]["ticket"] == pending["position"]
                and pending["side"] == 1 - opened[-1]["side"]
                and pending["volume"] == opened[-1]["volume"], "Неясная заявка закрытия")
        if pending["position"] in current:
            raise ConnectionLost("Выход не подтверждён, повтор запрещён")
    require(len(bot.legs) <= MAX_ENTRIES and len({r["ticket"] for r in bot.legs}) == len(bot.legs)
            and (not bot.legs or (bot.step and bot.step.is_finite() and bot.step > 0)),
            "Некорректный состав серии или шаг")
    for i, leg in enumerate(bot.legs):
        require(leg["side"] == i % 2 and decimal(leg["volume"]) == FIRST_LOT * 3**i,
                "Нарушена последовательность входов")
        match = pending and (pending["position"] == leg["ticket"] if pending["position"]
                             else i == len(bot.legs) - 1)
        closed = bool(leg["exit_order"] or (match and pending["position"]))
        require(not closed or bot.closing, "Выход вне фазы закрытия")
        deals = mt.history_deals_get(position=leg["identifier"])
        leg["exit_order"] = verify_history(mt, deals, leg, bot.magic, bot.feed.symbol,
                                           closed=closed, pending=pending if match else None)
        if not closed:
            p = current.get(leg["ticket"])
            require(p and leg_of(p) == leg, "Тикет отсутствует или позиция изменена")
            bot.tickets[p.ticket] = p
            bot.fees += sum(decimal(d.commission) + decimal(d.fee) for d in deals)
    bot.owned()
    bot.guard()
    if pending:
        bot.checkpoint()
    bot.report("RECOVERED", positions=list(bot.tickets), step=bot.step, closing=bot.closing,
               margin_blocked=bot.margin_blocked, total=bot.total)
