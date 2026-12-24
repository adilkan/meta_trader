"""Общие правила демотеста и локального воспроизведения. Только стандартная библиотека."""
from decimal import Decimal as D

from strategy import FIRST_LOT, MAX_ENTRIES, STEP, signal

CYCLES = 5
MAX_SPREAD = D("0.50")
MAX_LOT = D("2.43")
MAX_TOTAL = D("3.64")
MAX_LOSS = D("100")


class Halt(RuntimeError):
    """Больше не посылать заявок при неизвестном состоянии счёта."""


def require(ok, reason):
    if not ok:
        raise Halt(reason)


def entry_volume(positions):
    lots = positions[-1].lots * 3 if positions else FIRST_LOT
    require(len(positions) < MAX_ENTRIES and lots <= MAX_LOT
            and lots + sum(p.lots for p in positions) <= MAX_TOTAL, "Лимит объёма")
    return lots


def decision(positions, tick, net, step=STEP):
    if positions and net <= -MAX_LOSS:
        return "STOP"
    return signal(positions, tick, net, tick.ask - tick.bid > MAX_SPREAD, step)
