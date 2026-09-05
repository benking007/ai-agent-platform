#!/usr/bin/env python3
"""Count/key/value reconciliation for Phase 1-5 mirror/canonical pairs."""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict, dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.db_config import require_mysql_production
from core.db_connection import get_connection


@dataclass(frozen=True)
class Pair:
    source_key: str
    mirror_table: str
    canonical_table: str
    date_column: str
    instrument_join: str
    scope: str
    mirror_code: str
    comparisons: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class ForwardBranch:
    instrument_join: str
    scope: str
    mirror_predicate: str | None = None


def _pairs() -> dict[str, Pair]:
    a_scope = "ci.market IN ('SH','SZ','BJ')"
    return {
        "a_daily": Pair(
            "a_daily",
            "mirror_a_daily",
            "market_daily_kline",
            "trade_date",
            "ci.symbol=m.ts_code",
            a_scope,
            "ci.symbol",
            tuple(
                (name, name)
                for name in (
                    "open",
                    "high",
                    "low",
                    "close",
                    "pre_close",
                    "change",
                    "pct_chg",
                    "vol",
                    "amount",
                )
            ),
        ),
        "hk_daily": Pair(
            "hk_daily",
            "mirror_hk_daily",
            "market_daily_kline",
            "trade_date",
            "ci.symbol=m.ts_code",
            "ci.market='HK'",
            "ci.symbol",
            tuple(
                (name, name)
                for name in (
                    "open",
                    "high",
                    "low",
                    "close",
                    "pre_close",
                    "change",
                    "pct_chg",
                    "vol",
                    "amount",
                )
            ),
        ),
        "us_daily": Pair(
            "us_daily",
            "mirror_us_daily",
            "market_daily_kline",
            "trade_date",
            "ci.code=m.ts_code",
            "ci.market='US'",
            "ci.code",
            (
                ("close", "close"),
                ("open", "open"),
                ("high", "high"),
                ("low", "low"),
                ("pre_close", "pre_close"),
                ("pct_change", "pct_chg"),
                ("vol", "vol"),
                ("amount", "amount"),
                ("vwap", "vwap"),
            ),
        ),
        "a_daily_basic": Pair(
            "a_daily_basic",
            "mirror_a_daily_basic",
            "market_daily_basic",
            "trade_date",
            "ci.symbol=m.ts_code",
            a_scope,
            "ci.symbol",
            tuple(
                (name, name)
                for name in (
                    "close",
                    "turnover_rate",
                    "turnover_rate_f",
                    "volume_ratio",
                    "pe",
                    "pe_ttm",
                    "pb",
                    "ps",
                    "ps_ttm",
                    "dv_ratio",
                    "dv_ttm",
                    "total_share",
                    "float_share",
                    "free_share",
                    "total_mv",
                    "circ_mv",
                )
            ),
        ),
        "adj_factor": Pair(
            "adj_factor",
            "mirror_adj_factor",
            "market_adj_factor",
            "trade_date",
            "ci.symbol=m.ts_code",
            "ci.market IN ('SH','SZ','BJ','HK','US')",
            "IF(ci.market='US',ci.code,ci.symbol)",
            (("adj_factor", "adj_factor"),),
        ),
        "a_fina_indicator": Pair(
            "a_fina_indicator",
            "mirror_a_fina_indicator",
            "fundamental_fina_indicator",
            "end_date",
            "ci.symbol=m.ts_code",
            a_scope,
            "ci.symbol",
            (
                ("roe", "roe"),
                ("roa", "roa"),
                ("roe_dt", "roe_dt"),
                ("roe_waa", "roe_waa"),
                ("grossprofit_margin", "grossprofit_margin"),
                ("netprofit_margin", "netprofit_margin"),
                ("debt_to_assets", "debt_to_assets"),
                ("current_ratio", "current_ratio"),
                ("quick_ratio", "quick_ratio"),
                ("ar_turn", "ar_turnover"),
                ("assets_turn", "assets_turn"),
                ("ocfps", "ocfps"),
                ("cfps", "cfps"),
                ("netprofit_yoy", "netprofit_yoy"),
                ("or_yoy", "or_yoy"),
                ("op_yoy", "op_yoy"),
                ("eqt_yoy", "equity_yoy"),
                ("eps", "basic_eps"),
                ("dt_eps", "dt_eps"),
                ("bps", "bps"),
            ),
        ),
        "hk_fina_indicator": Pair(
            "hk_fina_indicator",
            "mirror_hk_fina_indicator",
            "fundamental_fina_indicator",
            "end_date",
            "ci.symbol=m.ts_code",
            "ci.market='HK'",
            "ci.symbol",
            (
                ("operate_income_yoy", "or_yoy"),
                ("gross_profit_ratio", "grossprofit_margin"),
                ("holder_profit_yoy", "netprofit_yoy"),
                ("basic_eps", "basic_eps"),
                ("diluted_eps", "dt_eps"),
                ("bps", "bps"),
                ("per_netcash_operate", "ocfps"),
            ),
        ),
        "us_fina_indicator": Pair(
            "us_fina_indicator",
            "mirror_us_fina_indicator",
            "fundamental_fina_indicator",
            "end_date",
            "ci.code=m.ts_code",
            "ci.market='US'",
            "ci.code",
            (
                ("operate_income_yoy", "or_yoy"),
                ("parent_holder_netprofit_yoy", "netprofit_yoy"),
                ("basic_eps", "basic_eps"),
                ("diluted_eps", "dt_eps"),
                ("gross_profit_ratio", "grossprofit_margin"),
                ("net_profit_ratio", "netprofit_margin"),
                ("roe_avg", "roe"),
                ("roa", "roa"),
            ),
        ),
    }


def _date_expr(alias: str, column: str) -> str:
    return (
        f"STR_TO_DATE({alias}.{column},'%%Y%%m%%d')"
        if alias == "m"
        else f"{alias}.{column}"
    )


def _range(alias: str, column: str) -> str:
    return f"{alias}.{column} BETWEEN %s AND %s"


def _mirror_date_param(value: str) -> str:
    compact = value.replace("-", "")
    if len(compact) != 8 or not compact.isdigit():
        raise ValueError(f"invalid date: {value!r}")
    date(int(compact[:4]), int(compact[4:6]), int(compact[6:]))
    return compact


def _forward_branches(pair: Pair) -> tuple[ForwardBranch, ...]:
    if pair.source_key == "adj_factor":
        return (
            ForwardBranch(
                "ci.symbol=m.ts_code",
                "ci.market IN ('SH','SZ','BJ','HK','US')",
                "m.ts_code LIKE '%%.%%'",
            ),
            ForwardBranch(
                "ci.code=m.ts_code",
                "ci.market='US'",
                "m.ts_code NOT LIKE '%%.%%'",
            ),
        )
    return (ForwardBranch(pair.instrument_join, pair.scope),)


def _branch_where(pair: Pair, branch: ForwardBranch) -> str:
    clauses = [_range("m", pair.date_column)]
    if branch.mirror_predicate:
        clauses.append(branch.mirror_predicate)
    return " AND ".join(clauses)


def _value_diff(pair: Pair) -> str:
    clauses = []
    for mirror, canonical in pair.comparisons:
        comparison = f"(ROUND(m.`{mirror}`,8) <=> ROUND(c.`{canonical}`,8))"
        if pair.source_key == "us_fina_indicator" and mirror == "roe_avg":
            # Tushare exposes both roe_avg and roe.  The mirror schema retains
            # only roe_avg, while canonical roe is COALESCE(roe_avg, roe).
            # A NULL mirror value therefore cannot disprove a populated
            # canonical fallback; compare only rows where roe_avg is present.
            comparison = f"(m.`{mirror}` IS NULL OR {comparison})"
        clauses.append(comparison)
    if pair.date_column == "end_date" and pair.source_key == "a_fina_indicator":
        clauses.append(
            "(STR_TO_DATE(NULLIF(m.ann_date,''),'%%Y%%m%%d') <=> c.ann_date)"
        )
    if pair.date_column == "end_date" and pair.source_key == "us_fina_indicator":
        clauses.append(
            "(STR_TO_DATE(NULLIF(m.notice_date,''),'%%Y%%m%%d') <=> c.ann_date)"
        )
    return "NOT (" + " AND ".join(clauses) + ")"


def _field_diffs(
    cur: Any,
    pair: Pair,
    join: str,
    where: str,
    params: tuple[Any, ...],
) -> dict[str, int]:
    expressions = []
    for i, (mirror, canonical) in enumerate(pair.comparisons):
        mismatch = f"NOT (ROUND(m.`{mirror}`,8) <=> ROUND(c.`{canonical}`,8))"
        if pair.source_key == "us_fina_indicator" and mirror == "roe_avg":
            mismatch = f"m.`{mirror}` IS NOT NULL AND {mismatch}"
        expressions.append(f"SUM({mismatch}) AS d{i}")
    labels = [f"{mirror}->{canonical}" for mirror, canonical in pair.comparisons]
    if pair.date_column == "end_date" and pair.source_key == "a_fina_indicator":
        expressions.append(
            "SUM(NOT (STR_TO_DATE(NULLIF(m.ann_date,''),'%%Y%%m%%d') "
            "<=> c.ann_date)) AS d_ann"
        )
        labels.append("ann_date->ann_date")
    if pair.date_column == "end_date" and pair.source_key == "us_fina_indicator":
        expressions.append(
            "SUM(NOT (STR_TO_DATE(NULLIF(m.notice_date,''),'%%Y%%m%%d') "
            "<=> c.ann_date)) AS d_ann"
        )
        labels.append("notice_date->ann_date")
    cur.execute(
        f"SELECT {','.join(expressions)} {join} "
        f"WHERE {where} AND c.id IS NOT NULL",
        params,
    )
    row = dict(cur.fetchone())
    values = [int(row.get(f"d{i}") or 0) for i in range(len(pair.comparisons))]
    if len(labels) > len(values):
        values.append(int(row.get("d_ann") or 0))
    return dict(zip(labels, values, strict=True))


def _one(cur: Any, sql: str, params: tuple[Any, ...]) -> int:
    cur.execute(sql, params)
    return int(cur.fetchone()["n"] or 0)


def _sample(cur: Any, sql: str, params: tuple[Any, ...]) -> list[dict[str, Any]]:
    cur.execute(sql, params)
    return [dict(row) for row in cur.fetchall()]


def reconcile_pair(
    cur: Any,
    pair: Pair,
    *,
    start_date: str,
    end_date: str,
    sample_limit: int,
) -> dict[str, Any]:
    canonical_params = (start_date, end_date)
    mirror_params = (
        _mirror_date_param(start_date),
        _mirror_date_param(end_date),
    )
    branches = _forward_branches(pair)
    forward_queries = []
    for branch in branches:
        mapped_from = (
            f"FROM `{pair.mirror_table}` m "
            f"JOIN core_instruments ci ON {branch.instrument_join} "
            f"AND {branch.scope} "
        )
        join = (
            f"{mapped_from}"
            f"LEFT JOIN `{pair.canonical_table}` c ON c.instrument_id=ci.id "
            f"AND c.{pair.date_column}={_date_expr('m', pair.date_column)} "
        )
        forward_queries.append((mapped_from, join, _branch_where(pair, branch)))

    mirror_total = _one(
        cur,
        f"SELECT COUNT(*) AS n FROM `{pair.mirror_table}` m "
        f"WHERE {_range('m', pair.date_column)}",
        mirror_params,
    )
    mapped = sum(
        _one(
            cur,
            f"SELECT COUNT(*) AS n {mapped_from} WHERE {where}",
            mirror_params,
        )
        for mapped_from, _, where in forward_queries
    )
    missing = sum(
        _one(
            cur,
            f"SELECT COUNT(*) AS n {join} WHERE {where} AND c.id IS NULL",
            mirror_params,
        )
        for _, join, where in forward_queries
    )
    common = mapped - missing
    value_diff = sum(
        _one(
            cur,
            f"SELECT COUNT(*) AS n {join} "
            f"WHERE {where} AND c.id IS NOT NULL AND {_value_diff(pair)}",
            mirror_params,
        )
        for _, join, where in forward_queries
    )
    branch_field_diffs = [
        _field_diffs(cur, pair, join, where, mirror_params)
        for _, join, where in forward_queries
    ]
    field_diffs = {
        label: sum(item[label] for item in branch_field_diffs)
        for label in branch_field_diffs[0]
    }
    legacy_lineage = sum(
        _one(
            cur,
            f"SELECT COUNT(*) AS n {join} "
            f"WHERE {where} AND c.id IS NOT NULL "
            "AND c.source='legacy_pre_phase1' "
            "AND c.quality_status='VERIFIED_LEGACY'",
            mirror_params,
        )
        for _, join, where in forward_queries
    )
    lineage_missing = sum(
        _one(
            cur,
            f"SELECT COUNT(*) AS n {join} "
            f"WHERE {where} AND c.id IS NOT NULL "
            "AND (c.source IS NULL OR c.fetched_at IS NULL "
            "OR c.ingest_run_id IS NULL OR c.raw_hash IS NULL "
            "OR c.quality_status IS NULL) "
            "AND NOT (c.source='legacy_pre_phase1' "
            "AND c.quality_status='VERIFIED_LEGACY')",
            mirror_params,
        )
        for _, join, where in forward_queries
    )
    comparison_exemptions: dict[str, int] = {}
    if pair.source_key == "us_fina_indicator":
        comparison_exemptions["roe_avg->roe:canonical_fallback"] = sum(
            _one(
                cur,
                f"SELECT COUNT(*) AS n {join} "
                f"WHERE {where} AND c.id IS NOT NULL "
                "AND m.roe_avg IS NULL AND c.roe IS NOT NULL",
                mirror_params,
            )
            for _, join, where in forward_queries
        )
    reverse_join = (
        f"FROM `{pair.canonical_table}` c "
        "JOIN core_instruments ci ON ci.id=c.instrument_id "
        f"LEFT JOIN `{pair.mirror_table}` m ON {pair.mirror_code}=m.ts_code "
        f"AND m.{pair.date_column}=DATE_FORMAT(c.{pair.date_column},'%%Y%%m%%d') "
    )
    canonical_only = _one(
        cur,
        f"SELECT COUNT(*) AS n {reverse_join} "
        f"WHERE {pair.scope} AND {_range('c', pair.date_column)} "
        f"AND m.ts_code IS NULL",
        canonical_params,
    )
    samples: list[dict[str, Any]] = []
    if sample_limit > 0 and (missing > 0 or value_diff > 0):
        sample_parts = [
            f"SELECT m.ts_code,"
            f"{_date_expr('m', pair.date_column)} AS business_date,"
            f"m.{pair.date_column} AS sort_date {join} "
            f"WHERE {where} AND (c.id IS NULL OR {_value_diff(pair)})"
            for _, join, where in forward_queries
        ]
        samples = _sample(
            cur,
            "SELECT sample_rows.ts_code,sample_rows.business_date FROM ("
            + " UNION ALL ".join(sample_parts)
            + ") sample_rows "
            "ORDER BY sample_rows.sort_date DESC,sample_rows.ts_code LIMIT %s",
            (*mirror_params * len(sample_parts), sample_limit),
        )
    return {
        **asdict(pair),
        "instrument_join_branches": [asdict(branch) for branch in branches],
        "start_date": start_date,
        "end_date": end_date,
        "mirror_rows": mirror_total,
        "mapped_rows": mapped,
        "unmapped_rows": mirror_total - mapped,
        "common_keys": common,
        "missing_in_canonical": missing,
        "canonical_only": canonical_only,
        "value_diff": value_diff,
        "field_diffs": field_diffs,
        "comparison_exemptions": comparison_exemptions,
        "legacy_lineage": legacy_lineage,
        "lineage_missing": lineage_missing,
        "samples": samples,
        "key_gate": missing == 0,
        "value_gate": value_diff == 0,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--start-date", default="2025-09-02")
    parser.add_argument(
        "--end-date",
        default=datetime.now(ZoneInfo("Asia/Shanghai")).date().isoformat(),
    )
    parser.add_argument("--source", action="append", choices=sorted(_pairs()))
    parser.add_argument("--sample-limit", type=int, default=20)
    parser.add_argument("--output")
    parser.add_argument("--fail-on-diff", action="store_true")
    args = parser.parse_args()
    require_mysql_production("reconcile_tushare_dual_write.py")
    selected = args.source or list(_pairs())
    conn = get_connection(read_timeout=120)
    try:
        cur = conn.cursor()
        results = [
            reconcile_pair(
                cur,
                _pairs()[source],
                start_date=args.start_date,
                end_date=args.end_date,
                sample_limit=max(0, args.sample_limit),
            )
            for source in selected
        ]
    finally:
        conn.close()
    payload = {
        "captured_at": datetime.now(ZoneInfo("Asia/Shanghai")).isoformat(),
        "results": results,
        "summary": {
            "pairs": len(results),
            "key_gate_passed": sum(item["key_gate"] for item in results),
            "value_gate_passed": sum(item["value_gate"] for item in results),
            "missing_in_canonical": sum(
                item["missing_in_canonical"] for item in results
            ),
            "value_diff": sum(item["value_diff"] for item in results),
        },
    }
    rendered = json.dumps(payload, ensure_ascii=False, indent=2, default=str)
    if args.output:
        output = Path(args.output)
        output.parent.mkdir(parents=True, exist_ok=True)
        output.write_text(rendered + "\n", encoding="utf-8")
    print(rendered)
    clean = all(item["key_gate"] and item["value_gate"] for item in results)
    return 1 if args.fail_on_diff and not clean else 0


if __name__ == "__main__":
    raise SystemExit(main())
