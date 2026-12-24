"""Пять серий XAUUSD в открытом терминале MetaQuotes-Demo. Только по явному запуску."""
import argparse
import asyncio
import json
import multiprocessing
import os
import secrets
import sqlite3
import time
from datetime import datetime, timezone
from decimal import Decimal as D
from pathlib import Path

from dotenv import load_dotenv

from mt5_runner.core import ConnectionLost, connect, demo_info
from mt5_runner.grid import ChartGrid
from mt5_runner.quotes import DemoFeed, decimal
from mt5_runner.recovery import Journal, leg_of, legacy_state, reconcile, verify_history
from paper import DATA, exclusive_runner, selected_account
from strategy import FIRST_LOT, GRID_CELLS, MAX_ENTRIES, Position, Tick
from trading_rules import CYCLES, MAX_LOSS, MAX_SPREAD, Halt, decision, entry_volume, require

SYMBOL = "XAUUSD"
SERVER = "MetaQuotes-Demo"


class DemoTest:
    def __init__(self, mt5, account, log, recovery=None, *, grid=None, journal=None, state=None):
        self.mt = mt5
        self.account = account
        self.log = log
        self.magic = 100000000 + secrets.randbelow(900000000)
        self.cycle = 1
        self.tickets = {}
        self.journal = journal
        self.legs = []
        self.pending = self.closing = None
        self.finished = False
        self.fees = D(0)
        self.total = D(0)
        self.margin_blocked = False
        self.last_report = 0
        self.feed = DemoFeed(mt5, account, SYMBOL)
        self.guard()
        spec = mt5.symbol_info(SYMBOL)
        if spec is None:
            raise ConnectionLost("Нет спецификации XAUUSD")
        self.grid = grid if grid is not None else ChartGrid(
            Path(mt5.terminal_info().data_path) / "MQL5" / "Files", account, decimal(spec.point))
        self.step = None
        self.grid_wait = False
        require(spec.trade_mode == mt5.SYMBOL_TRADE_MODE_FULL and spec.filling_mode & 1
                and spec.order_mode & 1, "Требуются рыночные заявки и FOK")
        require(self.feed.terms.contract == 100, "Изменился контракт XAUUSD")
        if state is not None:
            reconcile(self, state)
        elif recovery is None:
            require(mt5.positions_total() == 0 and mt5.orders_total() == 0,
                    "Для старта требуется пустой демосчёт без позиций и ордеров")
        else:
            self.recover_margin(recovery)

    def checkpoint(self):
        if self.journal:
            self.journal.save(dict(magic=self.magic, cycle=self.cycle, legs=self.legs,
                                   total=str(self.total), step=str(self.step) if self.step else None,
                                   margin_blocked=self.margin_blocked, pending=self.pending,
                                   closing=self.closing, finished=self.finished))

    def recover_margin(self, rows):
        """Продолжить только подтверждённые позиции после отказа из-за нехватки маржи."""
        require(rows[-1]["action"] == "HALT" and
                rows[-1]["reason"] == "Проверка заявки отклонена: 10019", "Нет отказа по марже")
        self.magic = rows[0]["magic"]
        completed = [r for r in rows if r["action"] == "CLOSE"]
        self.cycle = len(completed) + 1
        require(self.cycle <= CYCLES and not any(r["action"] == "STOP" for r in rows), "Тест завершён")
        self.total = D(completed[-1]["total"]) if completed else D(0)
        entries = [r for r in rows if r["action"] in ("BUY", "SELL") and r["cycle"] == self.cycle]
        require(0 < len(entries) <= MAX_ENTRIES and self.mt.orders_total() == 0, "Неясный состав серии")
        for r in entries:
            matches = self.mt.positions_get(ticket=r["ticket"])
            require(matches and len(matches) == 1, "Тикет не найден")
            p = matches[0]
            require(p.magic == self.magic == r["magic"] and p.symbol == SYMBOL
                    and p.ticket == r["ticket"] and p.price_open == r["price"] and p.volume == r["lots"]
                    and p.type == (self.mt.POSITION_TYPE_BUY if r["action"] == "BUY" else self.mt.POSITION_TYPE_SELL),
                    "Позиция не совпадает с исполнением в журнале")
            self.tickets[p.ticket] = p
            self.legs.append(leg_of(p))
            self.fees += sum(decimal(d.commission) + decimal(d.fee) for d in self.deals(p.identifier))
        self.owned()
        self.step = D(entries[-1]["step"])
        require(self.step.is_finite() and self.step > 0, "Нет подтверждённого шага сделки")
        self.margin_blocked = True

    def guard(self):
        mt = self.mt
        t = mt.terminal_info()
        if not t or not t.connected:
            raise ConnectionLost("Нет соединения с MT5")
        a = demo_info(mt, self.account)
        require(a.server == self.account.server == SERVER and a.currency == "USD"
                and a.margin_mode == mt.ACCOUNT_MARGIN_MODE_RETAIL_HEDGING and not a.fifo_close,
                "Нужен выбранный демосчёт MetaQuotes-Demo в USD с Hedging")
        require(t and t.connected and t.trade_allowed and not t.tradeapi_disabled
                and a.trade_allowed and a.trade_expert, "Нет подключения или разрешения на алготорговлю")

    def report(self, action, **fields):
        self.log(action, cycle=self.cycle, magic=self.magic, **fields)

    def owned(self):
        rows = self.mt.positions_get(symbol=SYMBOL)
        if rows is None:
            raise ConnectionLost("Не получены позиции")
        current = {p.ticket: p for p in rows if p.magic == self.magic}
        require(current.keys() == self.tickets.keys(), "Состав позиций теста изменился извне")
        for ticket, expected in self.tickets.items():
            p = current[ticket]
            require(p.identifier == expected.identifier and p.type == expected.type
                    and p.volume == expected.volume and p.price_open == expected.price_open,
                    "Позиция изменена вне теста")
        return current

    def fresh_tick(self):
        raw = self.mt.symbol_info_tick(SYMBOL)
        if raw is None:
            raise ConnectionLost("Нет котировки")
        return Tick(raw.time_msc, decimal(raw.bid), decimal(raw.ask))

    def snapshot(self, tick):
        positions = []
        net = self.fees
        current = self.owned()
        for ticket in self.tickets:
            p = current[ticket]
            buy = p.type == self.mt.POSITION_TYPE_BUY
            price, volume = decimal(p.price_open), decimal(p.volume)
            positions.append(Position("BUY" if buy else "SELL", price, volume, p.time_msc))
            move = tick.bid - price if buy else price - tick.ask
            net += volume * (move * self.feed.terms.contract - self.feed.terms.exit_fee)
            net += decimal(p.swap)
        return tuple(positions), net

    def request(self, side, lots, tick, ticket=None):
        mt = self.mt
        buy = side == "BUY"
        req = dict(action=mt.TRADE_ACTION_DEAL, symbol=SYMBOL, volume=float(lots),
                   type=mt.ORDER_TYPE_BUY if buy else mt.ORDER_TYPE_SELL,
                   price=float(tick.ask if buy else tick.bid), deviation=10,
                   magic=self.magic, comment=f"XAU{self.magic}-{self.cycle}-{secrets.token_hex(6)}",
                   type_time=mt.ORDER_TIME_GTC, type_filling=mt.ORDER_FILLING_FOK)
        if ticket is not None:
            req["position"] = ticket
        return req

    def send(self, req, cell=None):
        mt = self.mt
        require(not self.finished and self.pending is None, "Есть неподтверждённая заявка")
        self.guard()
        check = mt.order_check(req)
        if check is None or check.retcode in (mt.TRADE_RETCODE_CONNECTION, mt.TRADE_RETCODE_TIMEOUT):
            raise ConnectionLost("Нет ответа на проверку заявки")
        if check and check.retcode == mt.TRADE_RETCODE_NO_MONEY and "position" not in req:
            self.margin_blocked = True
            self.checkpoint()
            self.report("MARGIN_LIMIT", lots=req["volume"])
            return None
        require(check and check.retcode == 0, f"Проверка заявки отклонена: {getattr(check, 'retcode', None)}")
        self.owned()
        self.guard()
        if "position" not in req:
            latest = self.fresh_tick()
            positions, net = self.snapshot(latest)
            side = "BUY" if req["type"] == mt.ORDER_TYPE_BUY else "SELL"
            if (abs(self.feed.now_ms() - latest.time_ms) > 2500 or
                    decision(positions, latest, net, self.step) != side):
                self.report("SKIP_CHANGED_QUOTE")
                return None
            if cell is None or self.grid.read() != cell:
                self.report("SKIP_CHANGED_GRID")
                return None
            self.guard()
        self.report("REQUEST", request=req)
        self.pending = dict(tag=req["comment"], position=req.get("position"), side=req["type"],
                            volume=req["volume"], cell=str(cell) if cell else None)
        self.checkpoint()
        try:
            self.guard()
        except RuntimeError:
            # Здесь точно известно, что order_send ещё не вызывался.
            self.pending = None
            self.checkpoint()
            raise
        result = mt.order_send(req)
        if result is None or result.retcode in (mt.TRADE_RETCODE_CONNECTION, mt.TRADE_RETCODE_TIMEOUT,
                                                 mt.TRADE_RETCODE_PLACED):
            if self.journal:
                raise ConnectionLost("Нет ответа на заявку, нужна сверка с историей")
            raise Halt("Статус исполнения неизвестен. Проверьте вкладку Торговля")
        if result.retcode == mt.TRADE_RETCODE_DONE and result.order and result.deal:
            self.pending.update(order=result.order, deal=result.deal)
            self.checkpoint()
        self.report("REPLY", retcode=result.retcode, order=result.order, deal=result.deal,
                    volume=result.volume, price=result.price)
        if (result.retcode == mt.TRADE_RETCODE_NO_MONEY and "position" not in req
                and not result.order and not result.deal):
            self.pending = None
            self.margin_blocked = True
            self.checkpoint()
            self.report("MARGIN_LIMIT", lots=req["volume"])
            return None
        require(result.retcode == mt.TRADE_RETCODE_DONE and result.volume == req["volume"]
                and result.deal and result.order, f"Нет полного исполнения: {result.retcode}")
        return result

    def deals(self, identifier, closing=False):
        for _ in range(40):
            self.guard()
            deals = self.mt.history_deals_get(position=int(identifier))
            if deals and (not closing or any(d.entry == self.mt.DEAL_ENTRY_OUT for d in deals)):
                return deals
            time.sleep(0.05)
        raise ConnectionLost("MT5 не подтвердил историю позиции")

    def open(self, side, lots, tick):
        cell = self.grid.read()
        if cell is None:
            if not self.grid_wait:
                self.report("WAIT_GRID", reason=self.grid.problem)
                self.grid_wait = True
            return
        self.grid_wait = False
        next_step = cell * GRID_CELLS
        result = self.send(self.request(side, lots, tick), cell)
        if result is None:
            return
        for _ in range(40):
            self.guard()
            rows = self.mt.positions_get(ticket=result.order)
            if rows:
                p = rows[0]
                require(len(rows) == 1 and p.symbol == SYMBOL and p.magic == self.magic
                        and p.ticket == result.order and p.ticket not in self.tickets
                        and decimal(p.volume) == lots
                        and p.type == (self.mt.POSITION_TYPE_BUY if side == "BUY" else self.mt.POSITION_TYPE_SELL),
                        "Не удалось подтвердить принадлежность позиции")
                deals = self.deals(p.identifier)
                leg = leg_of(p)
                if self.journal:
                    verify_history(self.mt, deals, leg, self.magic, SYMBOL, closed=False, pending=self.pending)
                self.legs.append(leg)
                self.tickets[p.ticket] = p
                self.step = next_step
                self.fees += sum(decimal(d.commission) + decimal(d.fee) for d in deals)
                self.pending = None
                self.checkpoint()
                offset = self.step if side == "BUY" else -self.step
                self.report(side, ticket=p.ticket, price=p.price_open, lots=p.volume, fees=self.fees,
                            grid_cell=cell, step=self.step, exit_level=decimal(p.price_open)+offset,
                            reverse_level=decimal(p.price_open)-offset)
                return
            time.sleep(0.05)
        raise ConnectionLost("Не получен тикет позиции после исполнения")

    def close(self, reason):
        # Закрываем от большего объёма к меньшему, каждый раз по проверенному тикету.
        require(reason in ("STOP", "CLOSE") and self.closing in (None, reason)
                and self.legs and not self.pending, "Неверная фаза закрытия")
        self.closing = reason
        self.checkpoint()
        for ticket in reversed(list(self.tickets)):
            p = self.owned()[ticket]
            side = "SELL" if p.type == self.mt.POSITION_TYPE_BUY else "BUY"
            result = self.send(self.request(side, decimal(p.volume), self.fresh_tick(), ticket))
            for _ in range(40):
                self.guard()
                if self.mt.positions_get(ticket=ticket) == ():
                    break
                time.sleep(.05)
            else:
                raise ConnectionLost("Закрытие не подтверждено")
            leg = next(r for r in self.legs if r["ticket"] == ticket)
            leg["exit_order"] = result.order
            if self.journal:
                verify_history(self.mt, self.deals(p.identifier, closing=True), leg, self.magic,
                               SYMBOL, closed=True, pending=self.pending)
            del self.tickets[ticket]
            self.pending = None
            self.checkpoint()
        self.owned()
        ids = [leg["identifier"] for leg in self.legs]
        realized = sum(decimal(d.profit) + decimal(d.swap) + decimal(d.commission) + decimal(d.fee)
                       for identifier in ids for d in self.deals(identifier, closing=True))
        self.total += realized
        completed = self.cycle
        self.finished = reason == "STOP" or realized <= -MAX_LOSS or self.cycle >= CYCLES
        if not self.finished:
            self.cycle += 1
        self.legs = []
        self.closing = None
        self.step = None
        self.fees = D(0)
        self.margin_blocked = False
        self.checkpoint()
        self.log(reason, cycle=completed, magic=self.magic, positions=ids, realized=realized, total=self.total)
        return self.finished

    def run(self):
        self.checkpoint()
        self.report("RESUME" if self.legs or self.cycle > 1 else "START", cycles=CYCLES,
                    max_loss=MAX_LOSS, max_spread=MAX_SPREAD,
                    grid_mode="XauGrid M1", cells=GRID_CELLS, step=self.step)
        watermark = self.feed.after
        if self.closing:
            if self.close(self.closing):
                return
            watermark = max(watermark, self.fresh_tick().time_ms)
        while True:
            self.guard()
            ticks = self.feed.poll()
            for tick in ticks:
                if tick.time_ms <= watermark:
                    continue
                positions, net = self.snapshot(tick)
                action = decision(positions, tick, net, self.step)
                if time.monotonic() - self.last_report >= 15:
                    self.report("MARK", bid=tick.bid, ask=tick.ask, net=net,
                                positions=list(self.tickets), total=self.total, step=self.step)
                    self.last_report = time.monotonic()
                if not action:
                    continue
                # Не отправляем рыночную заявку по устаревшему сигналу из истории.
                fresh = self.fresh_tick()
                if action != "STOP":
                    if abs(self.feed.now_ms() - fresh.time_ms) > 2500:
                        continue
                    positions, net = self.snapshot(fresh)
                    action = decision(positions, fresh, net, self.step)
                    if not action:
                        continue
                if action in ("STOP", "CLOSE"):
                    if self.close(action):
                        return
                else:
                    if self.margin_blocked:
                        continue
                    self.open(action, entry_volume(positions), fresh)
                watermark = max(fresh.time_ms, self.fresh_tick().time_ms)
                break
            time.sleep(.08)


def log(action, **fields):
    print(json.dumps(dict(utc=datetime.now(timezone.utc).isoformat(), action=action, **fields),
                     ensure_ascii=False, default=str), flush=True)


def await_margin_rejection(name, magic):
    """Наблюдает только за исходным журналом. Не занимает подключение MT5."""
    require(name.isalnum() or all(c.isalnum() or c in "-_" for c in name), "Неверное имя журнала")
    path = DATA / (name + ".jsonl")
    with path.open(encoding="utf-8") as stream:
        records = []
        while True:
            line = stream.readline()
            if not line:
                if time.time() - path.stat().st_mtime > 600:
                    return None
                time.sleep(.25)
                continue
            row = json.loads(line)
            if not records:
                require(row["action"] == "START" and row["magic"] == magic, "Чужой запуск")
            if row["action"] != "MARK":
                records.append(row)
            if row["action"] == "HALT":
                if row["reason"] == "Проверка заявки отклонена: 10019":
                    return records
                return None
            if row["action"] == "STOP" or (row["action"] == "CLOSE" and row["cycle"] >= CYCLES):
                return None


def demo_journal(account):
    return Journal(DATA / "demo-five.sqlite3", account, SYMBOL)


def active_state(journal, magic=None):
    state = journal.load()
    require(state and not state["finished"], "Нет незавершённого демотеста")
    require(magic is None or state["magic"] == magic, "Запуск изменился, перезапуск запрещён")
    return state


def worker(account, magic):
    """Все подключения, включая первое, начинаются с одной и той же сверки."""
    try:
        with exclusive_runner():
            journal = demo_journal(account)
            state = active_state(journal, magic)
            with connect(account) as mt5:
                test = DemoTest(mt5, account, log, journal=journal, state=state)
                test.run()
    except ConnectionLost as exc:
        log("WAIT_MT5", reason=str(exc), magic=magic)
        raise SystemExit(75)
    except (RuntimeError, ValueError, ArithmeticError, OSError, sqlite3.Error, KeyboardInterrupt) as exc:
        log("HALT", reason=str(exc), magic=magic)
        raise SystemExit(2)


def supervise(account, magic):
    ctx = multiprocessing.get_context("spawn")
    delay = 1
    crashes = 0
    while True:
        started = time.monotonic()
        child = ctx.Process(target=worker, args=(account, magic))
        child.start()
        try:
            child.join()
        except KeyboardInterrupt:
            child.join(timeout=3)
            if child.is_alive():
                child.terminate()
                child.join()
            raise
        code = child.exitcode
        child.close()
        if code == 0:
            return
        if code == 2:
            raise SystemExit(1)
        if time.monotonic() - started > 60:
            delay, crashes = 1, 0
        if code != 75:
            crashes += 1
            require(crashes <= 3, "Повторяющийся сбой исполнителя, проверьте позиции в MT5")
        log("RESTART", magic=magic, delay=delay, exitcode=code)
        time.sleep(delay)
        delay = min(delay * 2, 30)


def main():
    load_dotenv()
    parser = argparse.ArgumentParser(allow_abbrev=False)
    parser.add_argument("--execute-five", action="store_true")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--watch-margin", nargs=2, metavar=("LOG", "MAGIC"))
    mode.add_argument("--resume", action="store_true", help="Только незавершённый тест, без нового старта")
    mode.add_argument("--from-log", metavar="NAME", help="Старый журнал XauGrid из paper_data без .jsonl")
    parser.add_argument("--login", required=True, type=int)
    args = parser.parse_args()
    require(args.from_log is None or args.from_log, "Не указано имя старого журнала")
    require(os.getenv("MT5_ATTACH_ONLY") == "1" and os.getenv("MT5_SERVER") == SERVER
            and os.getenv("MT5_SYMBOL") == SYMBOL, "Разрешён только открытый демосчёт XAUUSD")
    account = asyncio.run(selected_account(login=args.login))
    recovery = None
    if args.watch_margin:
        require(args.execute_five, "Нужен явный режим демоисполнения")
        recovery = await_margin_rejection(args.watch_margin[0], int(args.watch_margin[1]))
        if not recovery:
            return
        time.sleep(.3)
    if not args.execute_five:
        with exclusive_runner(), connect(account) as mt5:
            if args.resume or args.from_log:
                state = (active_state(demo_journal(account)) if args.resume
                         else legacy_state(DATA, args.from_log, SYMBOL))
                test = DemoTest(mt5, account, log, state=state)
                tick = test.fresh_tick()
                _, net = test.snapshot(tick)
                test.report("PREVIEW_ONLY", bid=tick.bid, ask=tick.ask, net_open=net,
                            quote_age_ms=test.feed.now_ms() - tick.time_ms)
                return
            test = DemoTest(mt5, account, log)
            cell = test.grid.read()
            require(cell is not None, f"Проверьте индикатор XauGrid M1. {test.grid.problem}")
            check = mt5.order_check(test.request("BUY", FIRST_LOT, test.fresh_tick()))
            require(check and check.retcode == 0, f"Проверка отклонена: {getattr(check, 'retcode', None)}")
            log("CHECK_OK", grid_cell=cell, step=cell * GRID_CELLS)
        return
    with exclusive_runner():
        journal = demo_journal(account)
        if args.resume:
            magic = active_state(journal)["magic"]
        else:
            previous = journal.load()
            require(not previous or previous["finished"],
                    "Есть незавершённый тест. Для сверки и продолжения используйте --resume")
            with connect(account) as mt5:
                state = legacy_state(DATA, args.from_log, SYMBOL) if args.from_log else None
                test = DemoTest(mt5, account, log, recovery, journal=journal, state=state)
                test.checkpoint()
                magic = test.magic
    supervise(account, magic)


if __name__ == "__main__":
    try:
        main()
    except (RuntimeError, ValueError, OSError, sqlite3.Error, KeyboardInterrupt) as exc:
        log("HALT", reason=str(exc))
        raise SystemExit(1)
