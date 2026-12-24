"""Offline XAUUSD replay from history_xau.py. No terminal connection or orders."""
import argparse
import csv
import json
from decimal import Decimal as D
from pathlib import Path

import numpy as np

from trading_rules import CYCLES, MAX_LOSS, MAX_SPREAD, decision, entry_volume
from history_xau import DAY, ROOT, stamp
from strategy import Position, STEP, Terms, Tick

START = 100_000
CENT = D("0.01")
DAY_MS = DAY * 1000


def load_day(folder, index):
    with np.load(folder / f"{index:02d}.npz") as z:
        ms, bid, ask = z["ms"], z["bid"], z["ask"]
    if (bid <= 0).any() or (ask < bid).any() or (np.diff(ms) < 0).any():
        raise ValueError("Bad tick data")
    return ms, bid, ask


def get_terms(meta):
    params = meta["terms"]
    terms = Terms(**{k: D(v) if isinstance(v, str) else v for k, v in params.items()})
    if terms.contract != 100 or terms.rollover_hour or terms.entry_fee or terms.exit_fee:
        raise ValueError("Replay supports a 100 oz contract, midnight rollover and zero commission")
    return terms


def replay(folder, days, mode, slip=0):
    """Prices in cents. Volume in hundredths of a lot = ounces. Balance in USD."""
    meta = json.loads((folder / "meta.json").read_text())
    terms = get_terms(meta)
    if mode not in ("once", "daily", "continuous"):
        raise ValueError(mode)
    step, spread_limit, loss_limit = int(STEP*100), int(MAX_SPREAD*100), int(MAX_LOSS*100)
    # Timestamps in the snapshot follow the broker clock.
    to_local = 6*3600 - meta["offset"]
    def local(ms):
        return stamp(ms//1000 + to_local)
    realized = net = peak = drawdown = 0.0
    history = []
    daily = []
    positions = []
    buys = sells = basis = 0
    swap = 0.0
    last_day = None
    blocked = finished = False
    start_ms = last_fill = completed_today = 0
    seen = None
    for index in reversed(range(days)):
        ms_arr, bids, asks = load_day(folder, index)
        before = realized + net
        count_before = len(history)
        for ms, bid, ask in zip(ms_arr.tolist(), bids.tolist(), asks.tolist()):
            day = ms // DAY_MS
            if day != last_day:
                if mode == "daily":
                    completed_today = 0
                last_day = day
                if positions:
                    swap = float(sum((terms.swap_buy if p.side == "BUY" else terms.swap_sell)
                                     * p.lots * terms.swap_days(p.time_ms, ms) for p in positions) * 100)
            if finished or (mode == "daily" and completed_today >= CYCLES):
                continue
            if ms <= last_fill:
                continue
            # Mark buys at bid and sells at ask, including accrued swaps.
            net = basis + buys*bid - sells*ask + swap
            equity = realized + net
            peak = max(peak, equity)
            drawdown = max(drawdown, peak - equity)
            if positions:
                move = bid - price if buy else price - ask
                if (net > -loss_limit and not (move >= step and net > 0)
                        and (blocked or move > -step or ask-bid > spread_limit)):
                    continue
            elif ask-bid > spread_limit:
                continue
            # Use the same decision and volume checks as the demo runner.
            tick = Tick(ms, D(bid)*CENT, D(ask)*CENT)
            exact = terms.net(tuple(positions), tick)
            if abs(float(exact*100)-net) > 0.00001:
                raise AssertionError("P&L mismatch")
            action = decision(tuple(positions), tick, exact)
            if action in ("STOP", "CLOSE"):
                pnl = float(exact*100) - slip*(buys+sells)
                realized += pnl
                drawdown = max(drawdown, peak - realized)
                history.append(dict(start=local(start_ms), end=local(ms),
                                    entries=len(positions), margin_blocked=blocked,
                                    result=action, pnl=round(pnl/100, 5),
                                    total=round(realized/100, 5)))
                completed_today += 1
                positions.clear()
                buys = sells = basis = 0
                net = swap = 0.0
                blocked = False
                last_fill = ms
                if mode == "once" and (len(history) >= CYCLES or action == "STOP"):
                    finished = True
                    break
                if mode == "daily" and action == "STOP":
                    completed_today = CYCLES
                continue
            if not action or blocked:
                continue
            lots = entry_volume(positions)
            qty = int(lots*100)
            is_buy = action == "BUY"
            # MetaQuotes-Demo uses margin on the larger leg at 1:1 leverage.
            new_buys = buys + (qty if is_buy else 0)
            new_sells = sells + (0 if is_buy else qty)
            margin = max(new_buys * ask, new_sells * bid)
            if margin > START*100 + equity - qty*(ask-bid+slip):
                if not positions:
                    raise ValueError("Insufficient initial margin")
                blocked = True
                continue
            if not positions:
                start_ms = ms
            buy = is_buy
            price = ask + slip if buy else bid - slip
            positions.append(Position(action, D(price)*CENT, lots, ms))
            buys, sells = new_buys, new_sells
            basis += (-qty if buy else qty) * price
            net = basis + buys*bid - sells*ask + swap
            drawdown = max(drawdown, peak - realized - net)
            last_fill = ms
        if len(ms_arr):
            seen = int(ms_arr[-1])
        daily.append(dict(start=stamp(meta["days"][index]["start"]+to_local),
                          ticks=len(ms_arr), closed=len(history)-count_before,
                          change=round((realized+net-before)/100, 5),
                          cumulative=round((realized+net)/100, 5)))
        if finished:
            break
    if positions:
        history.append(dict(start=local(start_ms), end=local(seen), entries=len(positions),
                            margin_blocked=blocked, result="OPEN", pnl=round(net/100, 5),
                            total=round((realized+net)/100, 5)))
    closed = [x for x in history if x["result"] != "OPEN"]
    stats = dict(days=days, mode=mode, slip=slip, closed=len(closed),
                 profit_count=sum(x["pnl"]>0 for x in closed),
                 stops=sum(x["result"]=="STOP" for x in closed),
                 margin_blocked=sum(x["margin_blocked"] for x in history),
                 max_entries=max((x["entries"] for x in history), default=0),
                 realized=round(realized/100, 2), floating=round(net/100, 2),
                 total=round((realized+net)/100, 2), drawdown=round(drawdown/100, 2),
                 last_action=history[-1]["end"] if history else None)
    return stats, history, daily


def export(file, rows):
    if not rows:
        return
    with file.open("w", newline="", encoding="utf-8-sig") as f:
        writer = csv.DictWriter(f, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", nargs="?", type=Path)
    parser.add_argument("--slip", type=int, default=0)
    args = parser.parse_args()
    folder = args.folder or max(ROOT.glob("*/meta.json")).parent
    meta = json.loads((folder / "meta.json").read_text())
    if len(meta["days"]) != 30 or any(x["missing"] for x in meta["days"]):
        raise ValueError("Incomplete snapshot")
    print("Ticks", sum(x["ticks"] for x in meta["days"]), "M1", sum(x["minutes"] for x in meta["days"]))
    results = []
    for days in (1, 30):
        for mode in ("once", "daily", "continuous"):
            stats, history, daily = replay(folder, days, mode, args.slip)
            print(stats, flush=True)
            results.append(stats)
            prefix = f"{mode}_{days}d_{args.slip}"
            export(folder / f"{prefix}_cycles.csv", history)
            export(folder / f"{prefix}_intervals.csv", daily)
    export(folder / f"summary_{args.slip}.csv", results)


if __name__ == "__main__":
    main()
