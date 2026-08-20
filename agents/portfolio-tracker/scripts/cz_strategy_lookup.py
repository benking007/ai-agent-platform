"""cz_strategy_lookup — 查询 cz100 策略 V5 当前持仓

底层走 fin-data MySQL（subprocess + venv），避免污染 portfolio-tracker 的环境。

主要查询：
  - get_v5_current_holdings() → 最新 risk_on 期的 100 只持仓 (code, name, rank)
  - get_v5_recent_changes(n_periods=2) → 近 N 期调入 / 调出对比
  - check_holding_in_v5(code) → 该股是否在 V5 当前组合内
"""
from __future__ import annotations
import json
import shlex
import subprocess
from pathlib import Path

FIN_DATA_VENV = "/root/workspace/ai-agent-platform/services/fin_data/.venv/bin/python"
FIN_DATA_SRC = "/root/workspace/ai-agent-platform/services/fin_data"


def _run_sql(sql: str, timeout: int = 30) -> list[dict]:
    """跑 SQL，返回 dict 列表。"""
    code = f"""
import sys, json
sys.path.insert(0, {FIN_DATA_SRC!r})
from db_connection import get_connection
conn = get_connection()
try:
    cur = conn.cursor()
    cur.execute({sql!r})
    cols = [d[0] for d in cur.description] if cur.description else []
    rows = []
    for r in cur.fetchall():
        if isinstance(r, dict):
            rows.append({{k: (None if v is None else (v.isoformat() if hasattr(v, 'isoformat') else v)) for k, v in r.items()}})
        else:
            rows.append({{cols[i]: (None if v is None else (v.isoformat() if hasattr(v, 'isoformat') else v)) for i, v in enumerate(r)}})
    print(json.dumps(rows, ensure_ascii=False, default=str))
finally:
    conn.close()
"""
    p = subprocess.run(
        [FIN_DATA_VENV, "-c", code],
        capture_output=True, timeout=timeout, text=True,
    )
    if p.returncode != 0:
        raise RuntimeError(f"SQL failed: {p.stderr[:500]}")
    try:
        return json.loads(p.stdout.strip())
    except Exception as e:  # noqa: BLE001
        raise RuntimeError(f"parse failed: {e}; stdout head: {p.stdout[:200]}")


def get_v5_current_holdings() -> dict:
    """V5 最新 risk_on 期持仓。"""
    sql = """SELECT h.rb_date, rs.state, h.composite_rank, h.ts_code, h.name, h.g1, h.g2
             FROM cz_strategy_holdings_retired_20260820 h
             JOIN cz_strategy_risk_state_retired_20260820 rs ON h.rb_date = rs.rb_date
             WHERE h.version = 'v5'
               AND h.rb_date = (SELECT MAX(rb_date) FROM cz_strategy_holdings_retired_20260820 WHERE version='v5')
             ORDER BY h.composite_rank"""
    try:
        rows = _run_sql(sql)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}
    if not rows:
        return {"ok": False, "error": "no rows"}
    return {
        "ok": True,
        "rebalance_date": rows[0].get("rb_date"),
        "state": rows[0].get("state"),
        "n_holdings": len(rows),
        "items": [
            {
                "ts_code": r.get("ts_code"),
                "name": r.get("name"),
                "rank": r.get("composite_rank"),
                "g1": r.get("g1"),
                "g2": r.get("g2"),
            }
            for r in rows
        ],
    }


def get_v5_recent_changes() -> dict:
    """V5 最近一期调入 / 调出对比上期。"""
    sql = """SELECT version, rb_date, ts_code, name, composite_rank
             FROM cz_strategy_holdings_retired_20260820
             WHERE version='v5'
               AND rb_date IN (
                   SELECT rb_date FROM (
                       SELECT DISTINCT rb_date FROM cz_strategy_holdings_retired_20260820
                       WHERE version='v5' ORDER BY rb_date DESC LIMIT 2
                   ) t
               )
             ORDER BY rb_date DESC, composite_rank"""
    try:
        rows = _run_sql(sql)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}
    if not rows:
        return {"ok": False, "error": "no rows"}
    dates = sorted({r.get("rb_date") for r in rows if r.get("rb_date")}, reverse=True)
    if len(dates) < 2:
        return {"ok": False, "error": "need at least 2 rebalance dates"}
    latest, prev = dates[0], dates[1]
    latest_codes = {r["ts_code"] for r in rows if r["rb_date"] == latest}
    prev_codes = {r["ts_code"] for r in rows if r["rb_date"] == prev}
    added = latest_codes - prev_codes
    removed = prev_codes - latest_codes
    name_map = {r["ts_code"]: r["name"] for r in rows}
    return {
        "ok": True,
        "latest_date": latest,
        "prev_date": prev,
        "added": [{"ts_code": c, "name": name_map.get(c)} for c in added],
        "removed": [{"ts_code": c, "name": name_map.get(c)} for c in removed],
        "n_added": len(added),
        "n_removed": len(removed),
    }


def intersect_with_codes(target_codes: list[str]) -> dict:
    """V5 当前持仓与给定代码列表的交集。

    Args:
        target_codes: list of ts_code with .SH/.SZ 后缀，或 6 位 bare
    """
    cur = get_v5_current_holdings()
    if not cur.get("ok"):
        return cur
    target_bare = {c.split(".")[0] for c in target_codes}
    matched = []
    for it in cur.get("items", []):
        bare = (it.get("ts_code") or "").split(".")[0]
        if bare in target_bare:
            matched.append(it)
    return {
        "ok": True,
        "rebalance_date": cur.get("rebalance_date"),
        "matched": matched,
        "n_matched": len(matched),
        "n_target": len(target_codes),
    }


if __name__ == "__main__":
    import sys as _s
    if len(_s.argv) < 2:
        print("Usage: cz_strategy_lookup.py current | changes | intersect <code1,code2,...>")
        _s.exit(0)
    if _s.argv[1] == "current":
        r = get_v5_current_holdings()
        print(json.dumps({"date": r.get("rebalance_date"), "state": r.get("state"), "n": r.get("n_holdings"), "top10": r.get("items", [])[:10]}, ensure_ascii=False, indent=2, default=str))
    elif _s.argv[1] == "changes":
        print(json.dumps(get_v5_recent_changes(), ensure_ascii=False, indent=2, default=str))
    elif _s.argv[1] == "intersect":
        codes = _s.argv[2].split(",") if len(_s.argv) > 2 else []
        print(json.dumps(intersect_with_codes(codes), ensure_ascii=False, indent=2, default=str))
