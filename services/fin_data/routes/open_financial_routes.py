"""Strict, bounded reads of consolidated original financial statements."""
from __future__ import annotations

from datetime import date
from decimal import Decimal, DecimalException
import json
import math
import re
from typing import Literal

from fastapi import APIRouter, HTTPException, Query
from fastapi.encoders import jsonable_encoder
from fastapi.responses import JSONResponse

from core.db_connection import get_connection
from core.db_config import is_mysql

router = APIRouter(prefix="/api/open-data/v1", tags=["open-data-source"])

# Only raw provider facts are published: the legacy normalized columns may
# substitute parent profit for total profit, or vice versa, during ingestion.
FIELDS = {
    "income": (
        "ebit", "ebitda", "fin_exp_int_exp", "total_revenue", "revenue", "int_income", "int_exp", "total_cogs", "oper_cost",
        "sell_exp", "admin_exp", "fin_exp", "biz_tax_surchg", "assets_impair_loss",
        "fv_value_chg_gain", "invest_income", "operate_profit", "non_oper_income",
        "non_oper_exp", "total_profit", "income_tax", "n_income", "n_income_attr_p",
        "minority_gain", "basic_eps", "diluted_eps", "oth_compr_income", "t_compr_income",
    ),
    "bs": (
        "total_share", "total_assets", "total_cur_assets", "money_cap", "notes_receiv", "accounts_receiv",
        "prepayment", "oth_receiv", "inventories", "total_nca", "lt_eqt_invest",
        "invest_real_estate", "fix_assets", "cip", "intan_assets", "goodwill",
        "defer_tax_assets", "total_liab", "total_cur_liab", "st_borr", "notes_payable",
        "acct_payable", "adv_receipts", "payroll_payable", "taxes_payable", "oth_payable",
        "total_ncl", "lt_borr", "bond_payable", "defer_tax_liab", "total_hldr_eqy_inc_min_int",
        "total_hldr_eqy_exc_min_int", "cap_rese", "surplus_rese", "undistr_porfit",
        "minority_int", "total_liab_hldr_eqy",
    ),
    "cf": (
        "n_cashflow_act", "c_inf_fr_operate_a", "c_fr_sale_sg", "recp_tax_rends",
        "c_paid_goods_s", "c_paid_to_for_empl", "c_paid_for_taxes", "st_cash_out_act",
        "n_cashflow_inv_act", "st_cash_in_inv_act", "st_cash_out_inv_act",
        "c_pay_acq_const_fiolta", "n_cash_flows_fnc_act", "st_cash_in_fnc_act",
        "st_cash_out_fnc_act", "c_recp_borrow", "c_prepay_amt_borr",
        "eff_fx_flu_cash", "n_incr_cash_cash_equ", "c_cash_equ_beg_period", "c_cash_equ_end_period",
    ),
}


from pathlib import Path
_STATEMENT_CONTRACT=json.loads((Path(__file__).resolve().parents[1]/'financial_products/statement_fields.json').read_text())
FIELDS={kind:tuple(sorted(set(FIELDS[kind])|set(_STATEMENT_CONTRACT['raw'][kind].values())|set(_STATEMENT_CONTRACT['pit'][kind].values()))) for kind in FIELDS}

def _iso(value):
    raw = str(value)
    if len(raw) == 8 and raw.isascii() and raw.isdigit():
        raw = raw[:4]+"-"+raw[4:6]+"-"+raw[6:]
    return date.fromisoformat(raw[:10]).isoformat()


class UnverifiedStatementIdentity(ValueError):
    """A candidate has no usable raw identity; it is never a financial fact."""


def _raw_statement_payload(raw, statement_type):
    payload = json.loads(raw) if isinstance(raw, (str, bytes)) else raw
    if isinstance(payload, dict) and "selected" in payload and "ts_code" not in payload:
        # This exact envelope is produced by sync/tushare_financial_backfill.py
        # _normalize_a_statements; selected remains the original provider row.
        expected = {"income": "income", "bs": "balancesheet", "cf": "cashflow"}[statement_type]
        if (type(payload.get("schema_version")) is int and payload["schema_version"] == 1
                and payload.get("source") == "tushare" and payload.get("endpoint") in {expected, "a_" + expected}
                and type(payload.get("raw_count")) is int and payload["raw_count"] > 0
                and isinstance(payload.get("selected"), dict)):
            return payload["selected"]
    return payload


def _verified_statement(row, symbol, name, statement_type):
    """A numeric DB identity is only a candidate; raw ts_code is authoritative.

    Historic crawler rows use int(stock code), whereas the canonical sink uses
    core_instruments.id. Their numeric domains can collide across securities.
    A foreign, syntactically valid raw identity is filtered before evaluating
    that security's statement quality. Missing/unparseable identity is unsafe.
    """
    raw = row["items_json"]
    payload = _raw_statement_payload(raw, statement_type)
    if not isinstance(payload, dict) or not isinstance(payload.get("ts_code"), str):
        raise UnverifiedStatementIdentity("Raw statement identity is unverified")
    raw_symbol = payload["ts_code"]
    if not re.fullmatch(r"(?:[0-9]{6}\.(?:SH|SZ|BJ)|[0-9]{5}\.HK|[A-Z][A-Z0-9]*(?:[.-][A-Z0-9]+)*)", raw_symbol):
        raise UnverifiedStatementIdentity("Invalid raw statement identity")
    if raw_symbol != symbol:
        return None
    if payload.get('currency') not in (None, '', 'CNY', 'RMB', '人民币', '人民币元'):
        raise ValueError('Financial currency does not match the CNY contract')
    period = _iso(row["end_date"])
    report_type = str(row["report_type"])
    if (str(payload.get("report_type")) != report_type or _iso(payload.get("end_date")) != period
            or period[5:] not in {"03-31", "06-30", "09-30", "12-31"}):
        raise ValueError("Raw statement report kind or period is unverified")
    publish = _iso(payload.get("f_ann_date") or payload.get("ann_date"))
    if publish < period:
        raise ValueError("Publication precedes report period")
    values, comparable = {}, []
    for field in FIELDS[statement_type]:
        value = payload.get(field)
        if value is None:
            comparable.append((field, None))
            continue
        if isinstance(value, bool):
            raise ValueError("Boolean financial value")
        number = Decimal(str(value))
        if not number.is_finite() or not math.isfinite(float(number)):
            raise ValueError("Non-finite financial value")
        comparable.append((field, number))
        values[field] = value if isinstance(value, (int, float)) else float(number)
    if not values:
        raise ValueError("No verified financial metrics")
    item = {"ts_code": symbol, "stock_name": name, "end_date": period,
            "publish_date": publish, "report_type": report_type, **values}
    # Compare actual financial values before any float conversion can round
    # large integers. JSON key order and 90 versus 90.0 are not conflicts.
    signature = (publish, tuple(comparable))
    return (period, report_type), item, signature


def _merge_verified_statements(previous, current):
    """Merge complementary original fields, reject contradictory known facts.

    Different ingestion versions may request different non-default Tushare
    fields. An omitted EBIT is unknown, not a conflicting zero. Both copies
    must independently verify identity/report/publication first. Decimal
    signatures retain exact comparisons for integers beyond float precision.
    """
    old_item, old_signature = previous
    item, signature = current
    if old_signature[0] != signature[0]:
        raise ValueError('Conflicting raw statement publication')
    old_values, new_values = dict(old_signature[1]), dict(signature[1])
    for field, value in new_values.items():
        if value is not None and old_values.get(field) is not None and old_values[field] != value:
            raise ValueError('Conflicting raw statement values')
    merged_values = {field: new_values.get(field) if new_values.get(field) is not None else old_values.get(field)
                     for field in old_values.keys() | new_values.keys()}
    return {**old_item, **item}, (signature[0], tuple(sorted(merged_values.items())))


def _single_financial_statements(
    stock_code: str = Query(pattern=r"^[0-9]{6}(\.(SH|SZ|BJ))?$"), *,
    statement_type: Literal["income", "bs", "cf"], report_start: date, report_end: date,
    page: int = 1, page_size: int = 100, _connection=None, _all=False,
):
    """Period-end filter, cumulative consolidated reports, latest stored restatement.

    Not a historical announcement-time view: ingestion upserts revisions. The
    original raw payload must verify code, report kind and period for every row
    before total and pagination are returned. No normalized numeric fallback.
    """
    if report_start > report_end or (report_end-report_start).days > 3660:
        raise HTTPException(400, "Report window must be ordered and at most 3660 days")
    conn = _connection
    try:
        if conn is None:
            conn = get_connection()
            conn.execute("START TRANSACTION READ ONLY" if is_mysql() else "BEGIN")
        cur = conn.cursor()
        column = "symbol" if "." in stock_code else "code"
        cur.execute(
            "SELECT id,symbol,code,name,market FROM core_instruments WHERE "+column+"=%s "
            "AND instrument_type='equity' AND is_index=0 AND governance_flag='active' "
            "AND market IN ('SH','SZ','BJ') AND currency='CNY' ORDER BY symbol LIMIT 5", (stock_code,),
        )
        masters = [dict(r) for r in cur.fetchall()]
        if len(masters) > 1 and "." not in stock_code:
            from core.a_share_master import is_valid_a_equity_code_for_market
            valid = [m for m in masters if is_valid_a_equity_code_for_market(m.get("code"), m.get("market"))]
            if len(valid) == 1:
                masters = valid
            else:
                candidates = ", ".join(sorted(str(m.get("symbol") or "") for m in masters))
                raise HTTPException(400, f"Ambiguous bare stock_code {stock_code}; candidates: {candidates}")
        if len(masters) != 1:
            raise HTTPException(400, "stock_code must resolve to one governed A-share equity")
        master = masters[0]
        candidates = sorted({int(master["id"]), int(master["code"])})
        placeholders = ",".join(["%s"] * len(candidates))
        cur.execute(
            "SELECT end_date,ann_date,report_type,items_json FROM fundamental_financial_statement "
            "WHERE instrument_id IN (" + placeholders + ") AND statement_type=%s AND end_date>=%s AND end_date<=%s "
            "AND report_type IN ('1','4') ORDER BY end_date,report_type LIMIT 1001",
            (*candidates, statement_type, report_start.isoformat(), report_end.isoformat()),
        )
        stored = cur.fetchall()
        if len(stored) > 1000:
            return JSONResponse(status_code=503, content={"error": "product_window_incomplete"})
        # First establish real identity and validate every matching row; only
        # then deduplicate the legacy/canonical encodings and prefer revisions.
        verified = {}
        unidentified = []
        for row in stored:
            try:
                match = _verified_statement(row, master["symbol"], master["name"], statement_type)
            except UnverifiedStatementIdentity:
                unidentified.append((_iso(row["end_date"]), str(row["report_type"])))
                continue
            if match is None:
                continue
            key, item, signature = match
            verified[key] = (_merge_verified_statements(verified[key], (item, signature))
                             if key in verified else (item, signature))
        if any(key not in verified for key in unidentified):
            raise UnverifiedStatementIdentity("An unverified candidate has no independent raw counterpart")
        # Prefer adjusted consolidated (4) over original consolidated (1).
        # Parent-only and single-quarter reports are excluded by the fixed SQL.
        by_period = {}
        for (period, report_type), (item, _) in sorted(verified.items()):
            if period not in by_period or report_type == "4":
                by_period[period] = item
        rows = [item for _, item in sorted(by_period.items())]
        offset = (page-1)*page_size
        return jsonable_encoder({"items": rows if _all else rows[offset:offset+page_size], "total": len(rows), "page": page,
                                 "page_size": page_size, "source": "financial_statements", "symbol":master['symbol'],
                                 "statement_type": statement_type, "units": {"amount": "CNY", "eps": "CNY_per_share"},
                                 "value_basis": "raw_consolidated_latest_revision", "date_filter": "report_period_end"})
    except HTTPException:
        raise
    except (ValueError, TypeError, KeyError, DecimalException, OverflowError):
        return JSONResponse(status_code=503, content={"error": "product_window_incomplete"})
    except Exception:
        return JSONResponse(status_code=503, content={"error": "data_source_unavailable"})
    finally:
        if conn is not None and _connection is None:
            conn.close()


@router.get('/stock/financial-statements')
def financial_statements(statement_type:Literal['income','bs','cf'], report_start:date, report_end:date,
                         stock_code:str|None=Query(None,pattern=r'^[0-9]{6}(\.(SH|SZ|BJ))?$'),
                         stock_codes:str|None=Query(None,max_length=250),
                         page:int=Query(1,ge=1,le=100000),page_size:int=Query(100,ge=1,le=500)):
    from financial_products.batch import selectors,combine
    codes=selectors(stock_code,stock_codes)
    if report_start>report_end or (report_end-report_start).days>3660:raise HTTPException(400,'Invalid statement window')
    conn=None
    try:
        conn=get_connection();conn.execute('START TRANSACTION READ ONLY' if is_mysql() else 'BEGIN')
        return combine(codes,lambda code:_single_financial_statements(code,statement_type=statement_type,
            report_start=report_start,report_end=report_end,page=1,page_size=500,_connection=conn,_all=True),page,page_size)
    except HTTPException:raise
    except (LookupError,ValueError,TypeError,DecimalException):return JSONResponse(status_code=503,content={'error':'product_window_incomplete'})
    except Exception:return JSONResponse(status_code=503,content={'error':'data_source_unavailable'})
    finally:
        if conn is not None:conn.close()
