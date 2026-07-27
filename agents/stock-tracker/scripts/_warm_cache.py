#!/usr/bin/env python3
"""Warm reversal_cache for a given trade-day range (parallel).

Usage: python3 _warm_cache.py <start> <end> [--also-dbasic <s2> <e2>]
"""
from __future__ import annotations

import sys
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

THIS = Path(__file__).resolve().parent
sys.path.insert(0, str(THIS))
import reversal_lib as rl


def warm_factor(td: str) -> tuple[str, int]:
    items = rl.fetch_factor_day(td)
    return td, len(items)


def warm_dbasic(td: str) -> tuple[str, int]:
    items = rl.fetch_daily_basic_day(td)
    return td, len(items)


def main() -> int:
    args = sys.argv[1:]
    if len(args) < 2:
        print("usage: _warm_cache.py <factor_start> <factor_end> [<dbasic_start> <dbasic_end>]")
        return 1

    start, end = args[0], args[1]
    tcal = rl.trade_days(start, end)
    print(f"warming factor: {len(tcal)} days ({tcal[0] if tcal else '-'} -> {tcal[-1] if tcal else '-'})")
    t0 = time.time()
    with ThreadPoolExecutor(max_workers=8) as ex:
        futs = {ex.submit(warm_factor, td): td for td in tcal}
        done = 0
        for f in as_completed(futs):
            td, n = f.result()
            done += 1
            if done % 20 == 0:
                print(f"  factor {done}/{len(tcal)}  last={td} n={n}", flush=True)
    print(f"factor done in {time.time()-t0:.1f}s")

    if len(args) >= 4:
        d_start, d_end = args[2], args[3]
        dcal = rl.trade_days(d_start, d_end)
        print(f"warming dbasic: {len(dcal)} days")
        t1 = time.time()
        with ThreadPoolExecutor(max_workers=8) as ex:
            futs = {ex.submit(warm_dbasic, td): td for td in dcal}
            done = 0
            for f in as_completed(futs):
                td, n = f.result()
                done += 1
                if done % 10 == 0:
                    print(f"  dbasic {done}/{len(dcal)}  last={td} n={n}", flush=True)
        print(f"dbasic done in {time.time()-t1:.1f}s")
    return 0


if __name__ == "__main__":
    sys.exit(main())
