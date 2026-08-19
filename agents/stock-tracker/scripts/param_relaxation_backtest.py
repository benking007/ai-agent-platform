#!/usr/bin/env python3
"""Plan A parameter relaxation backtest wrapper.

Temporarily patches vol_ratio threshold from <1.0 to <1.2 in both
reversal_lib.py and reversal_backtest_v2.py, runs the backtest with 
--max-mcap 1500000, then restores originals.

Outputs comparison to reports/param_relaxation_backtest.md
"""
import sys, os, shutil, json, time, subprocess
from pathlib import Path

THIS = Path(__file__).resolve().parent
AGENT = THIS.parent

LIB = AGENT / "scripts" / "reversal_lib.py"
BT = AGENT / "scripts" / "reversal_backtest_v2.py"
LIB_BK = AGENT / "scripts" / "reversal_lib.py.bak"
BT_BK = AGENT / "scripts" / "reversal_backtest_v2.py.bak"
VENV = Path("/root/workspace/ai-agent-platform/services/fin_data/.venv/bin/python")

def patch_vol_ratio():
    """Change vol_ratio threshold from 1.0 to 1.2 in both files."""
    # backup
    shutil.copy2(LIB, LIB_BK)
    shutil.copy2(BT, BT_BK)
    
    # Patch reversal_lib.py (two occurrences: lines ~505 and ~680)
    txt = LIB.read_text()
    count = txt.count(">= 1.0:")
    txt = txt.replace(">= 1.0:", ">= 1.2:")  
    LIB.write_text(txt)
    print(f"[patch] reversal_lib.py: replaced {count} occurrence(s) of '>= 1.0' -> '>= 1.2'")
    
    # Patch reversal_backtest_v2.py (line 52)
    txt2 = BT.read_text()
    count2 = txt2.count(">= 1.0:")
    txt2 = txt2.replace(">= 1.0:", ">= 1.2:")
    BT.write_text(txt2)
    print(f"[patch] reversal_backtest_v2.py: replaced {count2} occurrence(s) of '>= 1.0' -> '>= 1.2'")

def restore():
    if LIB_BK.exists():
        shutil.copy2(LIB_BK, LIB)
        LIB_BK.unlink()
        print("[restore] reversal_lib.py restored")
    if BT_BK.exists():
        shutil.copy2(BT_BK, BT)
        BT_BK.unlink()
        print("[restore] reversal_backtest_v2.py restored")

def run_backtest():
    start = "20251217"
    end = "20260520"
    hold_days = 20
    max_mcap = 1500000  # 150亿
    max_per_day = 10
    capital = 100000
    per_name_cap = 0.05
    report_name = "param_relaxation_backtest.md"
    
    cmd = [
        str(VENV), str(BT),
        "--start", start,
        "--end", end,
        "--hold-days", str(hold_days),
        "--max-mcap", str(max_mcap),
        "--max-per-day", str(max_per_day),
        "--capital", str(capital),
        "--per-name-cap", str(per_name_cap),
        "--report-name", report_name,
    ]
    
    t0 = time.time()
    print(f"[backtest] Running: {' '.join(cmd)}")
    result = subprocess.run(cmd, cwd=str(AGENT), capture_output=True, text=True, timeout=3600)
    elapsed = time.time() - t0
    print(f"[backtest] Completed in {elapsed:.0f}s (exit={result.returncode})")
    print(f"[backtest] STDOUT tail:\n{result.stdout[-2000:]}")
    if result.stderr:
        print(f"[backtest] STDERR tail:\n{result.stderr[-2000:]}")
    return result.returncode == 0

def main():
    try:
        patch_vol_ratio()
        ok = run_backtest()
        if ok:
            report = AGENT / "reports" / "param_relaxation_backtest.md"
            if report.exists():
                print(f"\n[OK] Report: {report}")
                print(report.read_text()[:3000])
            else:
                print("[WARN] Report not found")
        else:
            print("[FAIL] Backtest failed")
    finally:
        restore()

if __name__ == "__main__":
    main()
