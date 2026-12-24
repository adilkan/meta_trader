"""Read-only snapshot of XAUUSD ticks on the configured demo terminal."""
import asyncio
import json
import os
import time
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
from dotenv import load_dotenv

from mt5_runner.core import connect, demo_info
from mt5_runner.quotes import broker_terms
from paper import selected_account

SYMBOL = "XAUUSD"
DAY = 86400
ROOT = Path(__file__).parent / "paper_data" / "history"


def stamp(ts):
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M")


def fetch():
    load_dotenv()
    if os.getenv("MT5_ATTACH_ONLY") != "1":
        raise RuntimeError("Требуется авторизованный терминал MT5")
    account = asyncio.run(selected_account())
    with connect(account) as mt:
        a = demo_info(mt, account)
        spec = mt.symbol_info(SYMBOL)
        terms = broker_terms(mt, SYMBOL, a.currency)
        if not (a.server == "MetaQuotes-Demo" and a.leverage == 1 and spec.margin_hedged_use_leg
                and spec.digits == 2 and spec.trade_contract_size == 100):
            raise ValueError("Нужна спецификация демосчёта XAUUSD с плечом 1:1")
        offset = int(os.environ["MT5_TIME_OFFSET_HOURS"]) * 3600
        last = mt.symbol_info_tick(SYMBOL).time
        if abs(time.time() + offset - last) > 120:
            raise RuntimeError("Нет свежей цены для привязки часов MT5")
        end = last // 60 * 60
        folder = ROOT / str(end)
        folder.mkdir(parents=True, exist_ok=True)
        meta = dict(end=end, offset=offset, terms=asdict(terms), days=[])
        print(folder, stamp(end), terms, flush=True)
        for n in range(30):
            hi = end - DAY * n
            lo = hi - DAY
            demo_info(mt, account)
            rows = mt.copy_ticks_range(SYMBOL, lo, hi, mt.COPY_TICKS_ALL)
            if rows is None:
                raise RuntimeError((stamp(lo), mt.last_error()))
            ms = rows["time_msc"]
            valid = ((ms >= lo*1000) & (ms < hi*1000) & (rows["bid"] > 0)
                     & (rows["ask"] >= rows["bid"]) & np.isfinite(rows["ask"]))
            ms = ms[valid]
            if (np.diff(ms) < 0).any():
                raise RuntimeError("Нарушен порядок тиков")
            bid = np.rint(rows["bid"][valid]*100).astype(np.int32)
            ask = np.rint(rows["ask"][valid]*100).astype(np.int32)
            minutes = np.unique(ms // 60000)
            bars = mt.copy_rates_range(SYMBOL, mt.TIMEFRAME_M1, lo, hi-1)
            expected = bars["time"] // 60 if bars is not None else np.array([])
            missing = np.setdiff1d(expected, minutes)
            if len(missing):
                # В MT5 первая загрузка диапазона может вернуть неполную историю.
                extra = []
                for block in np.unique(missing // 60):
                    left = max(int(block)*3600, lo)
                    right = min((int(block)+1)*3600, hi)
                    chunk = mt.copy_ticks_range(SYMBOL, left, right, mt.COPY_TICKS_ALL)
                    if chunk is not None and len(chunk):
                        extra.append(chunk[np.isin(chunk["time_msc"] // 60000, missing)])
                if extra:
                    add = np.concatenate(extra)
                    idx = np.argsort(np.r_[ms, add["time_msc"]], kind="stable")
                    ms = np.r_[ms, add["time_msc"]][idx]
                    bid = np.r_[bid, np.rint(100*add["bid"]).astype(np.int32)][idx]
                    ask = np.r_[ask, np.rint(100*add["ask"]).astype(np.int32)][idx]
                    minutes = np.unique(ms // 60000)
            info = dict(start=lo, ticks=len(ms), minutes=len(minutes), bars=len(expected),
                        missing=len(np.setdiff1d(expected, minutes)))
            print(n, stamp(lo), info, flush=True)
            np.savez_compressed(folder / f"{n:02d}.npz", ms=ms, bid=bid, ask=ask)
            meta["days"].append(info)
            (folder / "meta.json").write_text(json.dumps(meta, default=str, indent=2), encoding="utf8")


if __name__ == "__main__":
    fetch()
