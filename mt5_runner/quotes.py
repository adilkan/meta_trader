"""Чтение спецификации и последовательности тиков демосчёта."""
import os
import time
from decimal import Decimal

from strategy import FIRST_LOT, MAX_ENTRIES, Terms, Tick
from .core import ConnectionLost, demo_info


def decimal(value):
    return Decimal(str(value))


def broker_terms(mt5, symbol, currency):
    info = mt5.symbol_info(symbol)
    if not info or not info.visible:
        raise ValueError(f"Добавьте {symbol} в Обзор рынка и проверьте MT5_SYMBOL")
    if currency != "USD" or info.currency_profit != "USD" or info.currency_base != "XAU":
        raise ValueError("Для этой модели нужны XAUUSD и счёт в USD")
    minimum, maximum, step = map(decimal, (info.volume_min, info.volume_max, info.volume_step))
    for i in range(MAX_ENTRIES):
        lot = FIRST_LOT * 3 ** i
        if not minimum <= lot <= maximum or step <= 0 or (lot - minimum) % step:
            raise ValueError(f"Объём {lot} не соответствует спецификации {symbol}")

    contract = decimal(info.trade_contract_size)
    mode = info.swap_mode
    if mode == mt5.SYMBOL_SWAP_MODE_DISABLED:
        factor = Decimal(0)
    elif mode == mt5.SYMBOL_SWAP_MODE_POINTS:
        factor = decimal(info.point) * contract
    elif (mode == mt5.SYMBOL_SWAP_MODE_CURRENCY_DEPOSIT
          or (mode == mt5.SYMBOL_SWAP_MODE_CURRENCY_MARGIN and info.currency_margin == "USD")
          or mode == getattr(mt5, "SYMBOL_SWAP_MODE_CURRENCY_PROFIT", None)):
        factor = Decimal(1)
    else:
        raise ValueError(f"Режим свопа MT5 {mode} не поддерживается")
    return Terms(
        contract=contract,
        entry_fee=Decimal(os.getenv("ENTRY_FEE_USD_PER_LOT", "0")),
        exit_fee=Decimal(os.getenv("EXIT_FEE_USD_PER_LOT", "0")),
        swap_buy=decimal(info.swap_long) * factor,
        swap_sell=decimal(info.swap_short) * factor,
        triple_day=info.swap_rollover3days,
        rollover_hour=int(os.getenv("ROLLOVER_HOUR", "0")),
    )


class DemoFeed:
    def __init__(self, mt5, account, symbol):
        self.mt5 = mt5
        self.account = account
        self.symbol = symbol
        self.offset_ms = int(os.getenv("MT5_TIME_OFFSET_HOURS", "0")) * 3600000
        info = self.check()
        self.terms = broker_terms(mt5, symbol, info.currency)
        # Кэшированная цена на момент подключения не подходит для первого входа.
        cached = mt5.symbol_info_tick(symbol)
        self.after = self.now_ms()
        if cached:
            self.check_clock(cached.time_msc)
            self.after = max(self.after, cached.time_msc)
        self.cursor = self.after
        self.consumed = 0
        self.last_poll = self.now_ms()

    def now_ms(self):
        return time.time_ns() // 1_000_000 + self.offset_ms

    def check_clock(self, timestamp):
        if timestamp > self.now_ms() + 5000:
            raise RuntimeError("Время MT5 опережает часы. Проверьте MT5_TIME_OFFSET_HOURS")

    def check(self):
        info = demo_info(self.mt5, self.account)
        terminal = self.mt5.terminal_info()
        if not terminal or not terminal.connected:
            raise ConnectionLost("Нет соединения с терминалом")
        if info.server != self.account.server:
            raise RuntimeError("Нет соединения с выбранным демо-сервером")
        return info

    def poll(self) -> list[Tick]:
        self.check()
        now = self.now_ms()
        latest = self.mt5.symbol_info_tick(self.symbol)
        if latest is None:
            raise ConnectionLost("MT5 не вернул котировку")
        self.check_clock(latest.time_msc)
        if self.cursor == self.after and now - self.after > 60000 and now - latest.time_msc > 60000:
            raise ConnectionLost("Нет свежих тиков. Проверьте сессию и MT5_TIME_OFFSET_HOURS")
        # Во время перерыва торгов открытая серия ждёт следующего тика.
        if latest.time_msc <= self.after or (latest.time_msc == self.cursor and now - self.cursor > 5000):
            self.last_poll = now
            return []
        if now - self.last_poll > 30000:
            raise ConnectionLost("Длительный перерыв в чтении тиков")
        # Запрашиваем с перекрытием. У нескольких тиков может совпадать time_msc.
        rows = self.mt5.copy_ticks_range(
            self.symbol, self.cursor // 1000, latest.time_msc // 1000 + 1, self.mt5.COPY_TICKS_ALL
        )
        if rows is None:
            raise ConnectionLost(f"Ошибка чтения тиков MT5 ({self.mt5.last_error()[0]})")
        if self.now_ms() - self.last_poll > 30000:
            raise ConnectionLost("Тайм-аут чтения истории тиков")
        self.check()
        ticks = []
        cursor, consumed = self.cursor, self.consumed
        skip = consumed
        for row in rows:
            ts = int(row["time_msc"])
            if ts <= self.after or ts < cursor or ts > latest.time_msc:
                continue
            if ts == cursor and skip:
                skip -= 1
                continue
            if ts > cursor:
                cursor, consumed, skip = ts, 0, 0
            ticks.append(Tick(ts, decimal(row["bid"]), decimal(row["ask"])))
            consumed += 1
        if cursor < latest.time_msc and now - cursor > 30000:
            raise ConnectionLost("История тиков MT5 отстаёт от текущей цены")
        self.cursor, self.consumed = cursor, consumed
        self.last_poll = now
        return ticks
