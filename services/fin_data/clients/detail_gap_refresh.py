"""Daily universes for the three instrument-detail gap datasets.

The crawl script and cron_store jobs call this module. It does not write
Tushare mirrors and does not advance financial watermarks. An empty upstream
response is a recorded empty, not a fabricated row.
"""

from __future__ import annotations

import os
import time
from typing import Any, Callable

FLOOR_BANK = "600036"
DEFAULT_US = ("BRK.B",)
DEFAULT_FEEDER = ("000216",)
SW_BANK_CODE = "801780.SI"
SW_BANK_NAME = "银行"


def split_codes(raw: str | None) -> list[str]:
    text = str(raw or "").replace("，", ",")
    return [part.strip() for part in text.split(",") if part.strip()]


def unique_codes(codes: list[str]) -> list[str]:
    seen: set[str] = set()
    out: list[str] = []
    for code in codes:
        key = str(code or "").strip()
        if not key:
            continue
        marker = key.upper()
        if marker in seen:
            continue
        seen.add(marker)
        out.append(key)
    return out


def listed_from_basic(rows: list[dict[str, Any]] | None, industry: str = "银行") -> list[str]:
    """``a_stock_basic.industry`` exact match. ``非银金融`` is not a bank."""
    found: list[str] = []
    for row in rows or []:
        if str(row.get("industry") or "") != industry:
            continue
        status = str(row.get("list_status") or "L").strip().upper()
        if status not in {"", "L"}:
            continue
        code = str(row.get("ts_code") or "").strip()
        if code:
            found.append(code)
    return found


def listed_from_sw(rows: list[dict[str, Any]] | None) -> list[str]:
    """申万一级银行成分。``l1_code=801780.SI`` or ``l1_name=银行``."""
    found: list[str] = []
    for row in rows or []:
        l1_name = str(row.get("l1_name") or "")
        l1_code = str(row.get("l1_code") or "")
        if l1_name != SW_BANK_NAME and l1_code != SW_BANK_CODE:
            continue
        code = str(row.get("ts_code") or row.get("con_code") or "").strip()
        if code:
            found.append(code)
    return found


def resolve_bank_codes(
    *,
    explicit: list[str] | None = None,
    basic_rows: list[dict[str, Any]] | None = None,
    sw_rows: list[dict[str, Any]] | None = None,
    stored: list[str] | None = None,
    industry: str = "银行",
) -> tuple[list[str], dict[str, Any]]:
    """Union operator codes, listed banks, 申万银行, and the last good snapshot.

    When every source is empty the audited sample ``600036`` is still refreshed,
    and ``discovery_empty`` tells the job to exit non-zero so the gap is visible.
    """
    from clients.eastmoney_bank_indicator import bare_code

    basic = [bare_code(code) for code in listed_from_basic(basic_rows, industry)]
    sw = [bare_code(code) for code in listed_from_sw(sw_rows)]
    explicit_codes = [bare_code(code) for code in (explicit or [])]
    stored_codes = [bare_code(code) for code in (stored or [])]
    discovered = unique_codes(explicit_codes + basic + sw + stored_codes)
    meta: dict[str, Any] = {
        "explicit": len(explicit or []),
        "basic": len(basic),
        "sw": len(sw),
        "stored": len(stored or []),
        "discovery_empty": not discovered,
    }
    if not discovered:
        meta["floor"] = FLOOR_BANK
        return [FLOOR_BANK], meta
    return discovered, meta


def resolve_sparse_codes(
    *,
    explicit: list[str] | None = None,
    stored: list[str] | None = None,
) -> list[str]:
    seed = list(explicit) if explicit else list(DEFAULT_US)
    return unique_codes(seed + list(stored or []))


def resolve_feeder_codes(
    *,
    explicit: list[str] | None = None,
    stored: list[str] | None = None,
) -> list[str]:
    seed = list(explicit) if explicit else list(DEFAULT_FEEDER)
    return unique_codes(seed + list(stored or []))


def run_batch(
    codes: list[str],
    refresh: Callable[[str], Any],
    *,
    attempts: int = 2,
    pace_s: float = 0.0,
    sleep=time.sleep,
) -> dict[str, Any]:
    """Retry each code. Exceptions stay failures; an empty list is a real empty."""
    items: list[dict[str, Any]] = []
    failed = 0
    tries = max(1, int(attempts))
    for index, code in enumerate(codes):
        last: Exception | None = None
        for attempt in range(tries):
            try:
                rows = refresh(code)
                count = len(rows) if isinstance(rows, list) else 0
                items.append({"code": code, "ok": True, "count": count, "attempts": attempt + 1})
                last = None
                break
            except Exception as exc:  # noqa: BLE001 - one code must not abort the batch
                last = exc
                if pace_s and attempt + 1 < tries:
                    sleep(pace_s)
        if last is not None:
            failed += 1
            items.append({
                "code": code,
                "ok": False,
                "count": 0,
                "attempts": tries,
                "error": f"{type(last).__name__}: {last}",
            })
        if pace_s and index + 1 < len(codes):
            sleep(pace_s)
    return {"count": len(codes), "failed": failed, "items": items}


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.getenv(name, str(default)))
    except ValueError:
        return default


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.getenv(name, str(default)))
    except ValueError:
        return default


def query_listed_banks(industry: str = "银行") -> tuple[list[dict[str, Any]], str | None]:
    try:
        from core.db import get_connection
    except Exception as exc:  # noqa: BLE001 - discovery must not hide the floor
        return [], f"{type(exc).__name__}: {exc}"
    conn = None
    try:
        conn = get_connection()
        cursor = conn.execute(
            "SELECT ts_code, industry, list_status FROM a_stock_basic "
            "WHERE industry = %s AND UPPER(TRIM(COALESCE(list_status, 'L'))) = 'L'",
            (industry,),
        )
        return [dict(row) for row in cursor.fetchall()], None
    except Exception as exc:  # noqa: BLE001
        return [], f"{type(exc).__name__}: {exc}"
    finally:
        if conn is not None:
            conn.close()


def _frame_rows(payload: Any) -> list[dict[str, Any]]:
    if payload is None:
        return []
    if isinstance(payload, list):
        return [row for row in payload if isinstance(row, dict)]
    to_dict = getattr(payload, "to_dict", None)
    if callable(to_dict):
        rows = to_dict(orient="records")
        if isinstance(rows, list):
            return [row for row in rows if isinstance(row, dict)]
    return []


def query_sw_banks() -> tuple[list[dict[str, Any]], str | None]:
    """申万一级银行成分。没有 token 或调用失败时返回空，不让银行日更整体失败。"""
    if os.getenv("BANK_INDICATOR_SW", "1") == "0":
        return [], "disabled"
    try:
        from clients.tushare_client_pool import call
    except Exception as exc:  # noqa: BLE001
        return [], f"{type(exc).__name__}: {exc}"
    try:
        payload = call(
            "index_member_all",
            l1_code=os.getenv("BANK_INDICATOR_SW_CODE", SW_BANK_CODE),
            is_new="Y",
        )
    except Exception as exc:  # noqa: BLE001 - token / 权限 / 空表都只记在报告里
        return [], f"{type(exc).__name__}: {exc}"
    return _frame_rows(payload), None


def bank_universe(explicit: list[str] | None = None) -> tuple[list[str], dict[str, Any]]:
    from clients.eastmoney_bank_indicator import list_stored_codes

    industry = os.getenv("BANK_INDICATOR_INDUSTRY", "银行")
    if explicit is None:
        explicit = split_codes(os.getenv("BANK_INDICATOR_CODES"))
    basic_rows, basic_error = query_listed_banks(industry)
    sw_rows, sw_error = query_sw_banks()
    codes, meta = resolve_bank_codes(
        explicit=explicit,
        basic_rows=basic_rows,
        sw_rows=sw_rows,
        stored=list_stored_codes(),
        industry=industry,
    )
    if basic_error:
        meta["basic_error"] = basic_error
    if sw_error:
        meta["sw_error"] = sw_error
    return codes, meta


def sparse_universe(explicit: list[str] | None = None) -> list[str]:
    from clients.us_sparse_fina import list_stored_codes

    if explicit is None:
        raw = os.getenv("US_SPARSE_FINA_CODES")
        explicit = split_codes(raw) if raw else None
    return resolve_sparse_codes(explicit=explicit, stored=list_stored_codes())


def feeder_universe(explicit: list[str] | None = None) -> list[str]:
    from clients.eastmoney_feeder_holdings import list_stored_codes

    if explicit is None:
        raw = os.getenv("FEEDER_HOLDINGS_CODES")
        explicit = split_codes(raw) if raw else None
    return resolve_feeder_codes(explicit=explicit, stored=list_stored_codes())


def run_job(job: str, explicit: list[str] | None = None) -> dict[str, Any]:
    """Run one daily refresh and return the JSON report. Does not sys.exit."""
    from clients.eastmoney_bank_indicator import refresh_bank_indicator
    from clients.eastmoney_feeder_holdings import refresh_feeder_holdings
    from clients.us_sparse_fina import refresh_sparse_fina

    meta: dict[str, Any] = {"job": job}
    if job == "bank":
        codes, discovered = bank_universe(explicit)
        meta.update(discovered)
        refresh = refresh_bank_indicator
    elif job == "us":
        codes = sparse_universe(explicit)
        meta["discovery_empty"] = False
        refresh = refresh_sparse_fina
    elif job == "feeder":
        codes = feeder_universe(explicit)
        meta["discovery_empty"] = False
        refresh = refresh_feeder_holdings
    else:
        raise ValueError(f"unknown job {job}")
    report = run_batch(
        codes,
        refresh,
        attempts=_env_int("DETAIL_GAP_RETRIES", 2),
        pace_s=_env_float("DETAIL_GAP_PACE_S", 0.4),
    )
    report.update(meta)
    report["exit_code"] = 1 if report["failed"] or report.get("discovery_empty") else 0
    return report
