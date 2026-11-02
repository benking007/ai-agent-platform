"""Feeder / FOF holdings when iFund ``fund_holdings`` has no stock or bond rows.

Eastmoney position payload exposes ``ETFCODE`` for ETF feeders (000216 → 518880)
and ``fundfofs`` for fund-of-funds. Stock table ``jjcc`` is empty for 000216, which
matches ``ifund.fund_holdings`` having zero rows. The fund-asset weight (``JJ``)
is attached only when a single target is disclosed, so the sleeve is not split
by guesswork.
"""

from __future__ import annotations

import json
import os
import sqlite3
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SOURCE = "eastmoney/FundMNInverstPosition"
_POSITION_URL = (
    "https://fundmobapi.eastmoney.com/FundMNewApi/FundMNInverstPosition"
    "?FCODE={code}&deviceid=1&plat=Iphone&product=EFund&version=6.5.5"
)
_ALLOC_URL = (
    "https://fundmobapi.eastmoney.com/FundMNewApi/FundMNAssetAllocationNew"
    "?FCODE={code}&deviceid=1&plat=Iphone&product=EFund&version=6.5.5"
)


def bare_fund_code(value: Any) -> str:
    text = str(value or "").strip().upper()
    if "." in text:
        text = text.split(".", 1)[0]
    for prefix in ("SH", "SZ", "BJ", "OF"):
        if text.startswith(prefix) and text[len(prefix):].isdigit():
            text = text[len(prefix):]
            break
    return text


def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    text = str(value).strip()
    if text in {"", "--", "—", "null", "None"}:
        return None
    try:
        number = float(text.replace("%", ""))
    except ValueError:
        return None
    if number != number or abs(number) == float("inf"):
        return None
    return number


def _quarter(date_text: str) -> tuple[str | None, str | None]:
    digits = "".join(ch for ch in str(date_text or "") if ch.isdigit())
    if len(digits) < 8:
        return None, None
    year, month, day = digits[:4], digits[4:6], digits[6:8]
    quarter = (int(month) - 1) // 3 + 1
    end = f"{year}{month}{day}"
    return f"{year}Q{quarter}", end


def _db_path() -> Path:
    raw = os.getenv("FEEDER_HOLDINGS_DB")
    if raw:
        return Path(raw)
    return Path(__file__).resolve().parent.parent / "data" / "feeder_holdings.sqlite"


def _connect() -> sqlite3.Connection:
    path = _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.row_factory = sqlite3.Row
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS feeder_holdings_status (
            fund_code TEXT PRIMARY KEY,
            status TEXT NOT NULL,
            row_count INTEGER,
            error TEXT,
            fetched_at TEXT NOT NULL
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS feeder_holdings (
            fund_code TEXT NOT NULL,
            end_date TEXT NOT NULL,
            period TEXT,
            symbol TEXT NOT NULL,
            name TEXT,
            ratio REAL,
            holding_type TEXT NOT NULL,
            weight_basis TEXT,
            source TEXT,
            fetched_at TEXT,
            PRIMARY KEY (fund_code, end_date, symbol, holding_type)
        )
        """
    )
    return conn


def parse_feeder_holdings(
    position_payload: Any,
    allocation_payload: Any = None,
    *,
    fund_code: str,
) -> list[dict[str, Any]]:
    """Normalize one Eastmoney position payload into portfolio-shaped rows."""
    datas = {}
    if isinstance(position_payload, dict):
        raw = position_payload.get("Datas")
        if isinstance(raw, dict):
            datas = raw
    expansion = ""
    if isinstance(position_payload, dict):
        expansion = str(position_payload.get("Expansion") or "")
    period, end_date = _quarter(expansion)
    fund_pct = None
    alloc_rows = []
    if isinstance(allocation_payload, dict) and isinstance(allocation_payload.get("Datas"), list):
        alloc_rows = [row for row in allocation_payload["Datas"] if isinstance(row, dict)]
    if alloc_rows:
        wanted = expansion[:10]
        chosen = next(
            (row for row in alloc_rows if str(row.get("FSRQ") or "")[:10] == wanted),
            alloc_rows[0],
        )
        fund_pct = _num(chosen.get("JJ"))
        if not end_date:
            period, end_date = _quarter(str(chosen.get("FSRQ") or ""))
    code = bare_fund_code(fund_code)
    items: list[dict[str, Any]] = []
    seen: set[str] = set()
    for raw in datas.get("fundfofs") or []:
        if not isinstance(raw, dict):
            continue
        symbol = str(raw.get("GPDM") or raw.get("FCODE") or raw.get("symbol") or "").strip()
        if not symbol or symbol in seen:
            continue
        seen.add(symbol)
        ratio = _num(raw.get("JZBL") if raw.get("JZBL") is not None else raw.get("PCTNV"))
        items.append(_portfolio_row(
            code,
            symbol=symbol,
            name=str(raw.get("GPJC") or raw.get("SHORTNAME") or raw.get("name") or symbol),
            ratio=ratio,
            period=period,
            end_date=end_date,
            weight_basis="fund_holding_disclosed" if ratio is not None else "fund_holding_unweighted",
        ))
    etf = str(datas.get("ETFCODE") or "").strip()
    if etf and etf not in seen:
        # One disclosed target: the fund-asset bucket is that sleeve, not a split.
        ratio = fund_pct if not items else None
        items.append(_portfolio_row(
            code,
            symbol=etf,
            name=str(datas.get("ETFSHORTNAME") or etf),
            ratio=ratio,
            period=period,
            end_date=end_date,
            weight_basis=(
                "asset_allocation_fund_pct" if ratio is not None else "target_etf_disclosed"
            ),
        ))
    return items


def _portfolio_row(
    fund_code: str,
    *,
    symbol: str,
    name: str,
    ratio: float | None,
    period: str | None,
    end_date: str | None,
    weight_basis: str,
) -> dict[str, Any]:
    return {
        "ts_code": f"{fund_code}.OF",
        "ann_date": None,
        "end_date": end_date,
        "period": period,
        "quarter": period,
        "symbol": symbol,
        "asset_code": symbol,
        "name": name,
        "asset_name": name,
        "mkv": None,
        "amount": None,
        "ratio": ratio,
        "hold_ratio": ratio,
        "stk_mkv_ratio": ratio,
        "stk_float_ratio": None,
        "holding_type": "fund",
        "weight_basis": weight_basis,
        "source": SOURCE,
    }


def _http_json(url: str, opener=None) -> Any:
    request = urllib.request.Request(
        url,
        headers={
            "User-Agent": os.getenv("EASTMONEY_USER_AGENT", "ai-agent-platform fin-data"),
            "Referer": "https://fund.eastmoney.com/",
        },
    )
    open_fn = opener or urllib.request.urlopen
    with open_fn(request, timeout=12) as response:
        return json.loads(response.read().decode("utf-8"))


def fetch_feeder_holdings(fund_code: str, *, opener=None) -> list[dict[str, Any]]:
    code = bare_fund_code(fund_code)
    if not code:
        return []
    position = _http_json(_POSITION_URL.format(code=code), opener=opener)
    try:
        allocation = _http_json(_ALLOC_URL.format(code=code), opener=opener)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
        allocation = None
    return parse_feeder_holdings(position, allocation, fund_code=code)


def _max_age_hours() -> float:
    try:
        return float(os.getenv("FEEDER_HOLDINGS_MAX_AGE_HOURS", "96"))
    except ValueError:
        return 96.0


def _is_fresh(stamp: str | None) -> bool:
    if not stamp:
        return False
    text = str(stamp).replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return False
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    age = datetime.now(timezone.utc) - parsed.astimezone(timezone.utc)
    return age.total_seconds() <= _max_age_hours() * 3600


def read_status(fund_code: str) -> dict[str, Any] | None:
    code = bare_fund_code(fund_code)
    path = _db_path()
    if not code or not path.exists():
        return None
    conn = _connect()
    try:
        row = conn.execute(
            "SELECT * FROM feeder_holdings_status WHERE fund_code = ?",
            (code,),
        ).fetchone()
    finally:
        conn.close()
    return dict(row) if row else None


def mark_status(
    fund_code: str,
    status: str,
    *,
    row_count: int | None = None,
    error: str | None = None,
) -> None:
    code = bare_fund_code(fund_code)
    if not code:
        return
    conn = _connect()
    try:
        conn.execute(
            """
            INSERT INTO feeder_holdings_status
                (fund_code, status, row_count, error, fetched_at)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(fund_code) DO UPDATE SET
                status=excluded.status,
                row_count=excluded.row_count,
                error=excluded.error,
                fetched_at=excluded.fetched_at
            """,
            (
                code,
                status,
                row_count,
                error,
                datetime.now(timezone.utc).isoformat(timespec="seconds"),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def list_stored_codes() -> list[str]:
    path = _db_path()
    if not path.exists():
        return []
    conn = _connect()
    try:
        found = conn.execute(
            "SELECT fund_code FROM feeder_holdings_status WHERE status = 'ok' ORDER BY fund_code"
        ).fetchall()
    finally:
        conn.close()
    return [str(row["fund_code"]) for row in found]


def read_store(fund_code: str) -> list[dict[str, Any]]:
    code = bare_fund_code(fund_code)
    path = _db_path()
    if not path.exists():
        return []
    conn = _connect()
    try:
        found = conn.execute(
            """
            SELECT * FROM feeder_holdings
            WHERE fund_code = ?
            ORDER BY end_date DESC, ratio DESC
            """,
            (code,),
        ).fetchall()
    finally:
        conn.close()
    if not found:
        return []
    latest = found[0]["end_date"]
    return [
        _portfolio_row(
            code,
            symbol=row["symbol"],
            name=row["name"] or row["symbol"],
            ratio=row["ratio"],
            period=row["period"],
            end_date=row["end_date"],
            weight_basis=row["weight_basis"] or "stored",
        )
        for row in found
        if row["end_date"] == latest
    ]


def write_store(fund_code: str, rows: list[dict[str, Any]]) -> int:
    code = bare_fund_code(fund_code)
    if not code or not rows:
        return 0
    conn = _connect()
    try:
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        for row in rows:
            conn.execute(
                """
                INSERT INTO feeder_holdings (
                    fund_code, end_date, period, symbol, name, ratio,
                    holding_type, weight_basis, source, fetched_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(fund_code, end_date, symbol, holding_type) DO UPDATE SET
                    period=excluded.period,
                    name=excluded.name,
                    ratio=excluded.ratio,
                    weight_basis=excluded.weight_basis,
                    source=excluded.source,
                    fetched_at=excluded.fetched_at
                """,
                (
                    code,
                    row.get("end_date") or "",
                    row.get("period"),
                    row.get("symbol") or row.get("asset_code"),
                    row.get("name"),
                    row.get("ratio"),
                    row.get("holding_type") or "fund",
                    row.get("weight_basis"),
                    row.get("source") or SOURCE,
                    stamp,
                ),
            )
        conn.commit()
    finally:
        conn.close()
    mark_status(code, "ok", row_count=len(rows))
    return len(rows)


def load_feeder_holdings(fund_code: str) -> list[dict[str, Any]]:
    """Prefer a fresh daily snapshot. Live Eastmoney runs only on a miss.

    Tests stay offline unless FEEDER_HOLDINGS_LIVE=1. A fresh empty status
    stays empty instead of replaying an older quarter as if it were current.
    """
    status = read_status(fund_code)
    stored = read_store(fund_code)
    if status and _is_fresh(status.get("fetched_at")):
        if status.get("status") == "empty":
            return []
        if stored and status.get("status") in {"ok", "error"}:
            return stored
    elif stored and not status:
        return stored
    if os.getenv("PYTEST_CURRENT_TEST") and os.getenv("FEEDER_HOLDINGS_LIVE") != "1":
        return stored
    try:
        rows = fetch_feeder_holdings(fund_code)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        mark_status(fund_code, "error", error=f"{type(exc).__name__}: {exc}", row_count=len(stored))
        return stored
    if rows:
        try:
            write_store(fund_code, rows)
        except sqlite3.Error:
            pass
        return rows
    mark_status(fund_code, "empty", row_count=0)
    return []


def refresh_feeder_holdings(fund_code: str) -> list[dict[str, Any]]:
    """Daily job entry. An empty upstream records empty and writes no holding rows."""
    try:
        rows = fetch_feeder_holdings(fund_code)
    except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as exc:
        mark_status(fund_code, "error", error=f"{type(exc).__name__}: {exc}")
        raise
    if rows:
        write_store(fund_code, rows)
    else:
        mark_status(fund_code, "empty", row_count=0)
    return rows
