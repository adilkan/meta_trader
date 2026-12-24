"""Одна виртуальная серия XAUUSD. Никаких зависимостей от MT5 и Telegram."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from typing import Callable, Literal

Side = Literal["BUY", "SELL"]
# Эталон для автономной симуляции и истории, где нет масштаба окна MT5.
GRID_CELL = Decimal("0.39")
GRID_CELLS = 5
STEP = GRID_CELL * GRID_CELLS
FIRST_LOT = Decimal("0.01")
MAX_ENTRIES = 6
ZERO = Decimal(0)


@dataclass(frozen=True)
class Tick:
    time_ms: int
    bid: Decimal
    ask: Decimal

    def __post_init__(self):
        if (self.time_ms < 0 or not self.bid.is_finite() or not self.ask.is_finite()
                or not ZERO < self.bid <= self.ask):
            raise ValueError("Некорректная котировка")


@dataclass(frozen=True)
class Position:
    side: Side
    price: Decimal
    lots: Decimal
    time_ms: int


def signal(positions: tuple[Position, ...], tick: Tick, net: Decimal, paused: bool, step=STEP):
    """Один переход по цене последнего исполнения, общий для обоих режимов."""
    if not positions:
        return None if paused else "BUY"
    last = positions[-1]
    buy = last.side == "BUY"
    move = tick.bid - last.price if buy else last.price - tick.ask
    if move >= step and net > ZERO:
        return "CLOSE"
    if move <= -step and not paused and len(positions) < MAX_ENTRIES:
        return "SELL" if buy else "BUY"
    return None


@dataclass(frozen=True)
class Terms:
    contract: Decimal
    entry_fee: Decimal = ZERO   # USD за лот
    exit_fee: Decimal = ZERO
    swap_buy: Decimal = ZERO    # USD за лот за один перенос, со знаком
    swap_sell: Decimal = ZERO
    triple_day: int = 3         # нумерация MT5, 0 = воскресенье
    rollover_hour: int = 0

    def __post_init__(self):
        values = (self.contract, self.entry_fee, self.exit_fee, self.swap_buy, self.swap_sell)
        if (not all(x.is_finite() for x in values) or self.contract <= 0
                or min(self.entry_fee, self.exit_fee) < 0
                or not 0 <= self.triple_day <= 6 or not 0 <= self.rollover_hour <= 23):
            raise ValueError("Проверьте контракт, комиссии и условия свопа")

    def swap_days(self, start_ms: int, end_ms: int) -> int:
        # Полночь завершает предыдущий день, вечерний перенос относится к дню тика.
        def trading_date(ms):
            timestamp = datetime.fromtimestamp(ms // 1000, timezone.utc)
            shift = 24 - self.rollover_hour if self.rollover_hour else 0
            return (timestamp + timedelta(hours=shift)).date()

        day, end = trading_date(start_ms), trading_date(end_ms)
        days = 0
        while day < end:
            if day.weekday() < 5:
                days += 3 if day.isoweekday() == self.triple_day else 1
            day += timedelta(days=1)
        return days

    def net(self, positions: tuple[Position, ...], tick: Tick) -> Decimal:
        total = ZERO
        for pos in positions:
            buy = pos.side == "BUY"
            move = tick.bid - pos.price if buy else pos.price - tick.ask
            rate = self.swap_buy if buy else self.swap_sell
            swap = rate * self.swap_days(pos.time_ms, tick.time_ms) if rate else ZERO
            total += pos.lots * (move * self.contract - self.entry_fee - self.exit_fee + swap)
        return total


@dataclass(frozen=True)
class Execution:
    action: Literal["BUY", "SELL", "CLOSE"]
    tick: Tick
    positions: tuple[Position, ...]
    net_usd: Decimal

    def __str__(self):
        if self.action == "CLOSE":
            detail = f"CLOSE {len(self.positions)} поз. Bid {self.tick.bid} Ask {self.tick.ask}"
        else:
            last = self.positions[-1]
            detail = f"#{len(self.positions)} {self.action} {last.lots} @ {last.price}"
        return f"[Виртуально] {detail} | итог серии {self.net_usd:f} USD"


class Series:
    """Создаётся только по команде запуска. После CLOSE повторно не используется."""

    def __init__(self, terms: Terms, confirm: Callable[[Execution], bool]):
        self.terms = terms
        self.confirm = confirm
        self.positions: tuple[Position, ...] = ()
        self.result: Decimal | None = None
        self.paused = False

    def on_tick(self, tick: Tick) -> Execution | None:
        if self.result is not None:
            return None
        positions = self.positions
        net = self.terms.net(positions, tick)
        side = signal(positions, tick, net, self.paused)
        if side is None:
            return None
        if side == "CLOSE":
            close = Execution("CLOSE", tick, positions, net)
            if self.confirm(close):
                self.result = net
                self.positions = ()
                return close
            return None
        lots = positions[-1].lots * 3 if positions else FIRST_LOT
        price = tick.ask if side == "BUY" else tick.bid
        opened = positions + (Position(side, price, lots, tick.time_ms),)
        entry = Execution(side, tick, opened, self.terms.net(opened, tick))
        if self.confirm(entry):
            self.positions = opened
            return entry
        return None
