"""CPU-only load test of open XAUUSD baskets. No terminal, secrets or trade transport."""
import argparse
import csv
import json
import math
import platform
import time
from collections import Counter
from decimal import Decimal as D
from pathlib import Path

from strategy import GRID_CELLS, Position, Terms, Tick
from trading_rules import decision, entry_volume


def peak_minute(folder: Path, destination: Path):
    """Use the busiest full minute of a saved history_xau.py snapshot."""
    import numpy as np
    best = 0
    for path in sorted(folder.glob("*.npz")):
        with np.load(path, allow_pickle=False) as saved:
            ms = saved["ms"]
            if not len(ms):
                continue
            minutes, counts = np.unique(ms // 60000, return_counts=True)
            peak = counts.argmax()
            if counts[peak] > best:
                best = counts[peak]
                index = ms // 60000 == minutes[peak]
                data = np.c_[ms[index], saved["bid"][index], saved["ask"][index]]
    if not best:
        raise ValueError("Нет тиков в указанной папке")
    np.savetxt(destination, data, fmt="%d", delimiter=",",
               header="server_ms,bid_cents,ask_cents", comments="")


def read_ticks(path):
    with path.open(encoding="utf8", newline="") as file:
        ticks = [Tick(int(ms), D(bid)/100, D(ask)/100)
                 for ms, bid, ask in list(csv.reader(file))[1:]]
    if len(ticks) < 2 or any(b.time_ms < a.time_ms for a, b in zip(ticks, ticks[1:])):
        raise ValueError("Нужны тики в хронологическом порядке")
    return ticks


def basket(first, index, depth):
    # Different prices and latched grids. Snapshots stay open so the full load
    # is measured even if the decision would normally close the series.
    step = (D("0.39"), D("0.58"), D("0.94"), D("0.99"))[index % 4] * GRID_CELLS
    initial = first.ask + D(index % 101 - 50) / 20
    positions = []
    for i in range(depth):
        side = "BUY" if i % 2 == 0 else "SELL"
        price = initial if side == "BUY" else initial - step
        positions.append(Position(side, price, entry_volume(positions), first.time_ms))
    return tuple(positions), step


def p99(values):
    return sorted(values)[math.ceil(.99 * len(values))-1]


def measure(ticks, count, depth):
    terms = Terms(D(100), swap_buy=D("-12.6"), swap_sell=D("-4.6"))
    accounts = [basket(ticks[0], i, depth) for i in range(count)]
    times, delays = [], []
    answers = Counter()
    elapsed = 0
    end = ticks[0].time_ms * 1_000_000
    for t in ticks:
        start = time.perf_counter_ns()
        for positions, step in accounts:
            net = terms.net(positions, t)
            action = decision(positions, t, net, step)
            if action in ("BUY", "SELL"):
                entry_volume(positions)
            answers[action or "HOLD"] += 1
        cost = time.perf_counter_ns() - start
        elapsed += cost
        times.append(cost/1e6)
        # Single serial worker with the original arrival timestamps, no sleeping.
        arrival = t.time_ms * 1_000_000
        end = max(end, arrival) + cost
        delays.append((end - arrival)/1e6)
    assert sum(answers.values()) == count * len(ticks)
    return dict(accounts=count, positions_per_account=depth, ticks=len(ticks),
                evaluations=count*len(ticks), cpu_wall_seconds=round(elapsed/1e9, 4),
                eval_per_second=round(count*len(ticks)*1e9/elapsed),
                p99_batch_ms=round(p99(times), 3), p99_with_queue_ms=round(p99(delays), 3),
                worst_with_queue_ms=round(max(delays), 3), decisions=dict(answers))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("ticks", type=Path)
    parser.add_argument("--extract", type=Path)
    parser.add_argument("--accounts", type=int, nargs="+", default=[1, 100, 500])
    parser.add_argument("--depth", type=int, choices=range(1, 7), default=3)
    args = parser.parse_args()
    if args.extract:
        peak_minute(args.extract, args.ticks)
    ticks = read_ticks(args.ticks)
    rates = Counter(t.time_ms // 1000 for t in ticks)
    print(json.dumps(dict(system=platform.system(), release=platform.release(),
                          python=platform.python_version(), start_ms=ticks[0].time_ms,
                          end_ms=ticks[-1].time_ms, peak_per_second=max(rates.values()))), flush=True)
    for count in args.accounts:
        if count <= 0:
            parser.error("Число счетов должно быть положительным")
        print(json.dumps(measure(ticks, count, args.depth)), flush=True)


if __name__ == "__main__":
    main()
