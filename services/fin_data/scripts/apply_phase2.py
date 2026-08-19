#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Phase 2：建 fundamental/flow 表 + 填充行业分类两表（不迁大表数据）。

用法（在 services/fin_data 下）：
  python3 scripts/apply_phase2.py
  python3 scripts/apply_phase2.py --skip-schema
  python3 scripts/apply_phase2.py --skip-industry
  python3 scripts/apply_phase2.py --verify-only

约束：只 CREATE 新 schema/新表 + INSERT 新表；禁止 DROP/ALTER 老表。
"""

from __future__ import annotations

import argparse
import os
import sys
import time
from datetime import date
from typing import Any, Optional

_HERE = os.path.dirname(os.path.abspath(__file__))
_FINDATA_ROOT = os.path.dirname(_HERE)
_MIGRATIONS = os.path.join(_FINDATA_ROOT, "migrations", "phase2_schema.sql")
if _FINDATA_ROOT not in sys.path:
    sys.path.insert(0, _FINDATA_ROOT)

from core.db_config import (  # noqa: E402
    DB_CHARSET,
    DB_HOST,
    DB_NAME,
    DB_PASSWORD,
    DB_PORT,
    DB_USER,
)
from core.symbol_utils import infer_cn_market, normalize_symbol  # noqa: E402

SW_EFFECTIVE = date(2021, 1, 1)
IND_EFFECTIVE = date(2026, 4, 21)

EXPECTED = [
    ("fundamental.financial_statement", "UNIQUE(instrument_id, report_type, end_date, statement_type)"),
    ("fundamental.fina_indicator", "UNIQUE(instrument_id, end_date)"),
    ("fundamental.earnings_forecast", "UNIQUE(instrument_id, end_date, report_type)"),
    ("fundamental.consensus_estimate", "UNIQUE(instrument_id, forecast_year, source)"),
    ("fundamental.f10_profile", "UNIQUE(instrument_id)"),
    ("fundamental.corporate_governance", "UNIQUE(instrument_id, event_type, event_date)"),
    ("flow.money_flow", "UNIQUE(instrument_id, trade_date)"),
    ("flow.margin", "UNIQUE(instrument_id, trade_date)"),
    ("flow.hsgt_flow", "UNIQUE(market, trade_date, direction)"),
    ("flow.block_trade", "UNIQUE(instrument_id, trade_date, seq)"),
    ("flow.dragon_tiger", "UNIQUE(instrument_id, trade_date, seat_type, seq)"),
    ("flow.sector_daily", "UNIQUE(industry_id, trade_date)"),
    ("flow.concept_topic", "UNIQUE(source, date, plate_code)"),
    ("flow.topic_stocks", "UNIQUE(topic_id, instrument_id, date)"),
    ("flow.stock_pool", "UNIQUE(source, date, instrument_id, pool_type)"),
    ("flow.popularity", "UNIQUE(instrument_id, date)"),
    ("flow.sentiment", "UNIQUE(date, time)"),
    ("flow.institutional_holdings", "UNIQUE(instrument_id, report_date, holder_type)"),
    ("flow.macro_indicator", "UNIQUE(source, indicator_code, period)"),
]


def log(msg: str) -> None:
    print(msg, flush=True)


def connect():
    import pymysql
    import pymysql.cursors

    return pymysql.connect(
        host=DB_HOST,
        port=DB_PORT,
        user=DB_USER,
        password=DB_PASSWORD,
        database=DB_NAME,
        charset=DB_CHARSET,
        cursorclass=pymysql.cursors.DictCursor,
        autocommit=False,
        connect_timeout=15,
        read_timeout=300,
        write_timeout=300,
    )


def table_exists(cur, schema: str, table: str) -> bool:
    cur.execute(
        "SELECT 1 FROM information_schema.TABLES "
        "WHERE TABLE_SCHEMA=%s AND TABLE_NAME=%s LIMIT 1",
        (schema, table),
    )
    return cur.fetchone() is not None


def count_table(cur, qualified: str) -> int:
    cur.execute(f"SELECT COUNT(*) AS n FROM {qualified}")
    return int(cur.fetchone()["n"])


def split_sql(path: str) -> list[str]:
    sql = open(path, encoding="utf-8").read()
    statements: list[str] = []
    buf: list[str] = []
    for line in sql.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("--"):
            continue
        buf.append(line)
        if stripped.endswith(";"):
            statements.append("\n".join(buf))
            buf = []
    if buf:
        statements.append("\n".join(buf))
    return statements


def exec_schema_sql(cur) -> list[tuple[str, str, bool, str]]:
    statements = split_sql(_MIGRATIONS)
    for stmt in statements:
        try:
            cur.execute(stmt)
            snippet = stmt.strip().split("\n", 1)[0][:80]
            log(f"  DDL ok: {snippet}")
        except Exception as ex:
            log(f"  DDL FAIL: {ex}")
            raise
    results = []
    for name, uk in EXPECTED:
        schema, table = name.split(".", 1)
        ok = table_exists(cur, schema, table)
        results.append((name, uk, ok, "created_or_exists" if ok else "MISSING"))
    return results


def probe_old_industry(cur) -> dict[str, Any]:
    info: dict[str, Any] = {"tables": {}}
    log("======== 探测老 industry* 表 ========")
    cur.execute("SHOW TABLES LIKE %s", ("%industry%",))
    rows = cur.fetchall()
    names = []
    if rows:
        key = list(rows[0].keys())[0]
        names = [r[key] for r in rows]
    log(f"SHOW TABLES LIKE '%industry%': {names}")
    for t in ("industry_categories", "industry_leaders", "industry_leader_history"):
        if not table_exists(cur, DB_NAME, t):
            info["tables"][t] = {"exists": False}
            log(f"  {t}: 不存在")
            continue
        cur.execute(f"DESCRIBE `{t}`")
        cols = [r["Field"] for r in cur.fetchall()]
        n = count_table(cur, f"`{t}`")
        info["tables"][t] = {"exists": True, "cols": cols, "rows": n}
        log(f"  {t}: rows={n} cols={cols}")
        cur.execute(f"SELECT * FROM `{t}` LIMIT 3")
        for r in cur.fetchall():
            log(f"    sample: {r}")
    cats = info["tables"].get("industry_categories", {})
    if cats.get("exists") and cats.get("rows", 0) > 0:
        cur.execute(
            "SELECT source, `level`, COUNT(*) n FROM industry_categories "
            "GROUP BY source, `level` ORDER BY source, `level`"
        )
        info["cat_dist"] = list(cur.fetchall())
        cur.execute(
            "SELECT "
            "SUM(code LIKE 'IND_%%') AS ind_star, "
            "SUM(CHAR_LENGTH(code) > 16) AS over16, "
            "COUNT(*) AS total "
            "FROM industry_categories"
        )
        info["cat_shape"] = cur.fetchone()
        log(f"  categories shape: {info['cat_shape']}")
    return info


def _cell(row: Any, *keys: str) -> Any:
    if row is None:
        return None
    if isinstance(row, dict):
        for k in keys:
            if k in row and row[k] not in (None, ""):
                return row[k]
        return None
    for k in keys:
        if hasattr(row, k):
            v = getattr(row, k)
            if v not in (None, ""):
                return v
    try:
        for k in keys:
            if k in row.index and row[k] not in (None, ""):
                return row[k]
    except Exception:
        pass
    return None


def _norm_sw_code(raw: Any) -> Optional[str]:
    if raw is None:
        return None
    try:
        if raw != raw:  # NaN
            return None
    except Exception:
        pass
    s = str(raw).strip()
    if not s or s.lower() in ("nan", "none", "0"):
        return None
    if "." in s:
        s = s.split(".", 1)[0]
    return s or None


def _level_int(raw: Any) -> Optional[int]:
    if raw is None:
        return None
    s = str(raw).strip().upper()
    if s in ("1", "L1"):
        return 1
    if s in ("2", "L2"):
        return 2
    if s in ("3", "L3"):
        return 3
    try:
        n = int(float(s))
        if n in (1, 2, 3):
            return n
    except Exception:
        return None
    return None


def _iter_df(df) -> list[Any]:
    if df is None:
        return []
    if hasattr(df, "to_dict"):
        try:
            return df.to_dict("records")
        except Exception:
            pass
    if hasattr(df, "__iter__"):
        return list(df)
    return []


def fill_sw_from_tushare(cur, conn) -> dict[str, Any]:
    """用 Tushare index_classify 填 SW 三级分类；可选 index_member_all 填映射。"""
    out: dict[str, Any] = {"source": "tushare.index_classify", "ok": False, "error": None}
    try:
        from clients.tushare_client_pool import call
    except Exception as e:
        out["error"] = f"import tushare_client_pool failed: {e}"
        log(f"  Tushare 客户端不可用: {e}")
        return out

    rows: list[dict] = []
    try:
        df = call("index_classify", src="SW2021")
        rows = [r for r in _iter_df(df)]
        if not rows:
            time.sleep(1.2)
            for lv in ("L1", "L2", "L3"):
                df = call("index_classify", src="SW2021", level=lv)
                rows.extend(_iter_df(df))
                time.sleep(0.6)
    except Exception as e:
        out["error"] = f"index_classify: {e}"
        log(f"  index_classify 失败: {e}")
        return out

    out["classify_raw"] = len(rows)
    log(f"  index_classify SW2021 raw={len(rows)}")
    if not rows:
        out["error"] = "index_classify 返回空"
        return out

    inserted = 0
    for r in rows:
        code = _norm_sw_code(_cell(r, "industry_code", "index_code"))
        name = _cell(r, "industry_name", "name")
        level = _level_int(_cell(r, "level"))
        if not code or level is None:
            continue
        if name is not None:
            name = str(name)[:64]
        cur.execute(
            "INSERT IGNORE INTO `core`.`industry_classification` "
            "(`standard`, `level`, `code`, `name`, `parent_id`) "
            "VALUES (%s,%s,%s,%s,NULL)",
            ("SW", level, code[:16], name),
        )
        inserted += int(cur.rowcount or 0)
    conn.commit()

    # parent_id：用 parent_code 归一后对同 standard 的上级 code 回填
    cur.execute(
        "SELECT id, `level`, code FROM `core`.`industry_classification` WHERE standard='SW'"
    )
    by_code_level = {(r["code"], int(r["level"])): int(r["id"]) for r in cur.fetchall()}
    parent_updates = 0
    for r in rows:
        code = _norm_sw_code(_cell(r, "industry_code", "index_code"))
        level = _level_int(_cell(r, "level"))
        parent_code = _norm_sw_code(_cell(r, "parent_code"))
        if not code or level is None or not parent_code:
            continue
        child_id = by_code_level.get((code, level))
        parent_id = by_code_level.get((parent_code, level - 1))
        if child_id and parent_id:
            cur.execute(
                "UPDATE `core`.`industry_classification` SET parent_id=%s "
                "WHERE id=%s AND parent_id IS NULL",
                (parent_id, child_id),
            )
            parent_updates += int(cur.rowcount or 0)
    conn.commit()

    # index_code(801010.SI) → industry_code(110000)，成分接口用前者
    idx_to_industry: dict[tuple[str, int], str] = {}
    for r in rows:
        level = _level_int(_cell(r, "level"))
        ind = _norm_sw_code(_cell(r, "industry_code"))
        idx = _norm_sw_code(_cell(r, "index_code"))
        if level is None or not ind:
            continue
        idx_to_industry[(ind, level)] = ind
        if idx:
            idx_to_industry[(idx, level)] = ind

    n_cls = count_table(cur, "`core`.`industry_classification`")
    out["classification_rows"] = n_cls
    out["inserted"] = inserted
    out["parent_updates"] = parent_updates
    out["ok"] = n_cls > 0
    log(f"  SW classification: inserted={inserted} parent_updates={parent_updates} total={n_cls}")

    map_info = fill_sw_member_map(cur, conn, call, idx_to_industry)
    out["map"] = map_info
    return out


def _load_idx_to_industry(call) -> dict[tuple[str, int], str]:
    df = call("index_classify", src="SW2021")
    mapping: dict[tuple[str, int], str] = {}
    for r in _iter_df(df):
        level = _level_int(_cell(r, "level"))
        ind = _norm_sw_code(_cell(r, "industry_code"))
        idx = _norm_sw_code(_cell(r, "index_code"))
        if level is None or not ind:
            continue
        mapping[(ind, level)] = ind
        if idx:
            mapping[(idx, level)] = ind
    return mapping


def fill_sw_member_map(cur, conn, call, idx_to_industry: Optional[dict] = None) -> dict[str, Any]:
    info: dict[str, Any] = {"source": "tushare.index_member_all", "ok": False}
    if idx_to_industry is None:
        try:
            idx_to_industry = _load_idx_to_industry(call)
        except Exception as e:
            info["error"] = f"reload classify map: {e}"
            log(f"  无法重建 index_code→industry_code: {e}")
            return info

    mems: list[Any] = []
    try:
        df = call("index_member_all", is_new="Y")
        mems = _iter_df(df)
        log(f"  index_member_all 全量试探 raw={len(mems)}")
    except Exception as e:
        log(f"  index_member_all 全量失败: {e}")

    # 默认接口常截断约 3000 行；按 L1 拆拉补全
    l1_codes = sorted({k[0] for k in idx_to_industry if k[1] == 1 and k[0].startswith("80")})
    if not l1_codes:
        # fallback: 从已入库 L1 无法反查 index_code，用 classify 再拉
        try:
            df_c = call("index_classify", src="SW2021", level="L1")
            l1_codes = [
                _norm_sw_code(_cell(r, "index_code"))
                for r in _iter_df(df_c)
                if _norm_sw_code(_cell(r, "index_code"))
            ]
        except Exception as e:
            log(f"  取 L1 index_code 失败: {e}")
    # 还原带 .SI 的完整代码再请求
    l1_full = [f"{c}.SI" if "." not in c else c for c in l1_codes]
    if len(mems) < 4000 and l1_full:
        log(f"  按 L1 拆拉成分（{len(l1_full)} 个一级），节流 0.7s/次")
        seen = {(
            _cell(r, "ts_code"),
            _cell(r, "l1_code"),
            _cell(r, "l2_code"),
            _cell(r, "l3_code"),
        ) for r in mems}
        for i, l1 in enumerate(l1_full, 1):
            try:
                df = call("index_member_all", l1_code=l1, is_new="Y")
                extra = 0
                for r in _iter_df(df):
                    key = (
                        _cell(r, "ts_code"),
                        _cell(r, "l1_code"),
                        _cell(r, "l2_code"),
                        _cell(r, "l3_code"),
                    )
                    if key in seen:
                        continue
                    seen.add(key)
                    mems.append(r)
                    extra += 1
                log(f"    L1 {i}/{len(l1_full)} {l1}: +{extra} (cum={len(mems)})")
            except Exception as e:
                log(f"    L1 {l1} 跳过: {e}")
            time.sleep(0.7)

    info["member_raw"] = len(mems)
    log(f"  index_member_all merged raw={len(mems)}")
    if not mems:
        info["error"] = "empty"
        return info

    cur.execute(
        "SELECT id, `level`, code FROM `core`.`industry_classification` WHERE standard='SW'"
    )
    by_code_level = {(r["code"], int(r["level"])): int(r["id"]) for r in cur.fetchall()}

    cur.execute(
        "SELECT id, symbol, code, market FROM `core`.`instruments` "
        "WHERE market IN ('SH','SZ','BJ')"
    )
    inst_by_symbol: dict[str, int] = {}
    for r in cur.fetchall():
        inst_by_symbol[str(r["symbol"]).upper()] = int(r["id"])

    mapped = 0
    skipped_inst = 0
    skipped_ind = 0
    batch: list[tuple] = []
    for r in mems:
        ts_code = _cell(r, "ts_code", "con_code")
        if not ts_code:
            continue
        inst_id = inst_by_symbol.get(str(ts_code).upper())
        if inst_id is None:
            try:
                sym = normalize_symbol(str(ts_code))
                inst_id = inst_by_symbol.get(sym.upper())
            except Exception:
                inst_id = None
        if inst_id is None:
            skipped_inst += 1
            continue
        triples = (
            (1, _norm_sw_code(_cell(r, "l1_code"))),
            (2, _norm_sw_code(_cell(r, "l2_code"))),
            (3, _norm_sw_code(_cell(r, "l3_code"))),
        )
        hit_any = False
        for level, raw_code in triples:
            if not raw_code:
                continue
            industry_code = idx_to_industry.get((raw_code, level), raw_code)
            industry_id = by_code_level.get((industry_code, level))
            if industry_id is None:
                continue
            hit_any = True
            batch.append((inst_id, industry_id, "SW", level, SW_EFFECTIVE))
        if not hit_any:
            skipped_ind += 1
        if len(batch) >= 1000:
            mapped += _insert_map_batch(cur, batch)
            batch.clear()
            conn.commit()
    if batch:
        mapped += _insert_map_batch(cur, batch)
        conn.commit()

    n_map = count_table(cur, "`core`.`instrument_industry_map`")
    info["mapped"] = mapped
    info["skipped_inst"] = skipped_inst
    info["skipped_ind"] = skipped_ind
    info["map_rows"] = n_map
    info["ok"] = n_map > 0
    log(
        f"  SW map: inserted={mapped} skipped_inst={skipped_inst} "
        f"skipped_ind={skipped_ind} total={n_map}"
    )
    return info


def _insert_map_batch(cur, batch: list[tuple]) -> int:
    cur.executemany(
        "INSERT IGNORE INTO `core`.`instrument_industry_map` "
        "(`instrument_id`, `industry_id`, `standard`, `level`, `effective_date`) "
        "VALUES (%s,%s,%s,%s,%s)",
        batch,
    )
    return int(cur.rowcount or 0)


def fill_ind_fallback(cur, conn) -> dict[str, Any]:
    """老表非标准 SW：仅迁 code<=16 的 IND_* 分类；映射从 industry_leaders。"""
    out: dict[str, Any] = {"source": "industry_categories(IND_*) fallback", "ok": False}
    if not table_exists(cur, DB_NAME, "industry_categories"):
        out["error"] = "industry_categories 不存在"
        return out

    cur.execute(
        "SELECT id, code, name, parent_code, `level` FROM industry_categories "
        "WHERE CHAR_LENGTH(code) <= 16"
    )
    cats = cur.fetchall()
    inserted = 0
    for r in cats:
        level = int(r["level"] or 1)
        if level not in (1, 2, 3):
            level = 1
        cur.execute(
            "INSERT IGNORE INTO `core`.`industry_classification` "
            "(`standard`, `level`, `code`, `name`, `parent_id`) "
            "VALUES (%s,%s,%s,%s,NULL)",
            ("IND", level, r["code"], (r["name"] or "")[:64]),
        )
        inserted += int(cur.rowcount or 0)
    conn.commit()

    cur.execute(
        "SELECT id, code FROM `core`.`industry_classification` WHERE standard='IND'"
    )
    id_by_code = {r["code"]: int(r["id"]) for r in cur.fetchall()}
    parent_updates = 0
    for r in cats:
        parent = r.get("parent_code")
        if not parent or parent not in id_by_code or r["code"] not in id_by_code:
            continue
        cur.execute(
            "UPDATE `core`.`industry_classification` SET parent_id=%s "
            "WHERE id=%s AND parent_id IS NULL",
            (id_by_code[parent], id_by_code[r["code"]]),
        )
        parent_updates += int(cur.rowcount or 0)
    conn.commit()

    n_cls = count_table(cur, "`core`.`industry_classification`")
    out["inserted"] = inserted
    out["parent_updates"] = parent_updates
    out["classification_rows"] = n_cls
    out["ok"] = n_cls > 0
    log(f"  IND fallback classification: inserted={inserted} total={n_cls}")

    if not table_exists(cur, DB_NAME, "industry_leaders"):
        out["map"] = {"skipped": "industry_leaders 不存在"}
        return out

    cur.execute(
        "SELECT id, symbol, code, market FROM `core`.`instruments`"
    )
    inst_by_symbol = {str(r["symbol"]).upper(): int(r["id"]) for r in cur.fetchall()}
    inst_by_code_mkt = {}
    cur.execute("SELECT id, code, market FROM `core`.`instruments`")
    for r in cur.fetchall():
        inst_by_code_mkt[(str(r["code"]), str(r["market"]))] = int(r["id"])

    cur.execute(
        "SELECT industry_code, stock_code, listing, start_date "
        "FROM industry_leaders "
        "WHERE (end_date IS NULL OR end_date='') "
        "AND CHAR_LENGTH(industry_code) <= 16"
    )
    leaders = cur.fetchall()
    batch: list[tuple] = []
    mapped = 0
    skipped = 0
    for r in leaders:
        industry_id = id_by_code.get(r["industry_code"])
        if not industry_id:
            skipped += 1
            continue
        listing = (r.get("listing") or "CN").upper()
        code = str(r["stock_code"]).strip()
        inst_id = None
        if listing == "HK":
            try:
                sym = normalize_symbol(code, "HK")
                inst_id = inst_by_symbol.get(sym.upper())
            except Exception:
                inst_id = None
        else:
            mkt = infer_cn_market(code)
            if mkt:
                inst_id = inst_by_code_mkt.get((code.zfill(6) if code.isdigit() else code, mkt))
                if inst_id is None:
                    try:
                        sym = normalize_symbol(code, mkt)
                        inst_id = inst_by_symbol.get(sym.upper())
                    except Exception:
                        pass
        if inst_id is None:
            skipped += 1
            continue
        cur.execute(
            "SELECT `level` FROM `core`.`industry_classification` WHERE id=%s",
            (industry_id,),
        )
        lv_row = cur.fetchone()
        level = int(lv_row["level"]) if lv_row else 1
        eff = r.get("start_date") or IND_EFFECTIVE
        batch.append((inst_id, industry_id, "IND", level, eff))
        if len(batch) >= 500:
            mapped += _insert_map_batch(cur, batch)
            batch.clear()
            conn.commit()
    if batch:
        mapped += _insert_map_batch(cur, batch)
        conn.commit()

    n_map = count_table(cur, "`core`.`instrument_industry_map`")
    out["map"] = {"mapped": mapped, "skipped": skipped, "map_rows": n_map}
    log(f"  IND fallback map: inserted={mapped} skipped={skipped} total={n_map}")
    return out


def verify(cur) -> None:
    log("======== SHOW TABLES FROM fundamental ========")
    cur.execute("SHOW TABLES FROM `fundamental`")
    rows = cur.fetchall()
    key = list(rows[0].keys())[0] if rows else None
    names = [r[key] for r in rows] if key else []
    log(str(names))
    for t in names:
        log(f"  fundamental.{t}: {count_table(cur, f'`fundamental`.`{t}`')}")

    log("======== SHOW TABLES FROM flow ========")
    cur.execute("SHOW TABLES FROM `flow`")
    rows = cur.fetchall()
    key = list(rows[0].keys())[0] if rows else None
    names = [r[key] for r in rows] if key else []
    log(str(names))
    for t in names:
        log(f"  flow.{t}: {count_table(cur, f'`flow`.`{t}`')}")

    log("======== 行业两表 ========")
    for schema, table in (
        ("core", "industry_classification"),
        ("core", "instrument_industry_map"),
    ):
        n = count_table(cur, f"`{schema}`.`{table}`")
        log(f"  {schema}.{table}: {n}")
        cur.execute(f"SELECT * FROM `{schema}`.`{table}` LIMIT 5")
        for r in cur.fetchall():
            log(f"    sample: {r}")
    cur.execute(
        "SELECT standard, `level`, COUNT(*) n FROM `core`.`industry_classification` "
        "GROUP BY standard, `level` ORDER BY standard, `level`"
    )
    for r in cur.fetchall():
        log(f"  classification dist: {r}")
    cur.execute(
        "SELECT standard, `level`, COUNT(*) n FROM `core`.`instrument_industry_map` "
        "GROUP BY standard, `level` ORDER BY standard, `level`"
    )
    for r in cur.fetchall():
        log(f"  map dist: {r}")


def show_uniques(cur) -> list[tuple[str, str, bool, str]]:
    results = []
    for name, uk in EXPECTED:
        schema, table = name.split(".", 1)
        ok = table_exists(cur, schema, table)
        results.append((name, uk, ok, "ok" if ok else "MISSING"))
        log(f"  {name:42} {uk:56} {'OK' if ok else 'FAIL'}")
    return results


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--skip-schema", action="store_true")
    ap.add_argument("--skip-industry", action="store_true")
    ap.add_argument("--map-only", action="store_true", help="只补 SW 标的↔行业映射")
    ap.add_argument("--verify-only", action="store_true")
    args = ap.parse_args()

    conn = connect()
    cur = conn.cursor()
    try:
        if args.verify_only:
            verify(cur)
            show_uniques(cur)
            return 0

        if args.map_only:
            log("======== 仅补 SW 映射 ========")
            from clients.tushare_client_pool import call
            fill_sw_member_map(cur, conn, call)
            verify(cur)
            return 0

        probe = probe_old_industry(cur)

        if not args.skip_schema:
            log("======== 执行 phase2_schema.sql ========")
            results = exec_schema_sql(cur)
            conn.commit()
            for name, uk, ok, note in results:
                log(f"  {name}: {uk} -> {note}")

        if not args.skip_industry:
            log("======== 填充行业两表 ========")
            cat_shape = (probe.get("cat_shape") or {}) if probe else {}
            is_standard_sw = False
            if cat_shape.get("total"):
                # 全是 IND_* 自定义题材池，不是申万/中证/GICS 标准分类
                is_standard_sw = int(cat_shape.get("ind_star") or 0) == 0
            fill = None
            if is_standard_sw:
                log("  老表判定为标准分类，尝试迁入（standard 按实际）")
                fill = fill_ind_fallback(cur, conn)
                fill["note"] = "treated as standard-like (non IND_*)"
            else:
                log("  老表为自定义 IND_* 题材池（非 SW 标准，且 227 个 code>16 无法落入 VARCHAR(16)）")
                log("  主线：Tushare index_classify SW2021")
                fill = fill_sw_from_tushare(cur, conn)
                if not fill.get("ok"):
                    log("  Tushare 失败，回退迁入 IND_*（仅 code<=16）")
                    fill["fallback"] = fill_ind_fallback(cur, conn)
            log(f"  fill result: {fill}")

        log("======== 验证 ========")
        verify(cur)
        show_uniques(cur)
        return 0
    finally:
        cur.close()
        conn.close()


if __name__ == "__main__":
    raise SystemExit(main())
