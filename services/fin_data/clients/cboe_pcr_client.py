"""Cboe Put/Call Ratio crawler for US temperature sentiment."""

from __future__ import annotations

import asyncio
import csv
import copy
import math
import time
from datetime import date, datetime, timedelta, timezone
from io import StringIO
from typing import Any

import httpx
from bs4 import BeautifulSoup

CBOE_PCR_URL = "https://www.cboe.com/us/options/market_statistics/daily/"
CBOE_PCR_PAGE_URL = "https://www.cboe.com/markets/us/options/market-statistics/daily"
CBOE_PCR_CSV_URL = "https://www.cboe.com/us/options/market_statistics/daily/daily_sdo"

CBOE_PCR_TTL_SEC = 6 * 60 * 60

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,text/csv,application/csv,*/*",
    "Accept-Language": "en-US,en;q=0.9",
}

_PCR_CACHE: tuple[float, dict[str, Any]] | None = None


def _generated_at() -> str:
    # 对外 generated_at：UTC 时间戳（美股源按 UTC 日，非北京时区）
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _clone(payload: dict[str, Any]) -> dict[str, Any]:
    return copy.deepcopy(payload)


def _as_float(value: Any) -> float | None:
    if value is None:
        return None
    if isinstance(value, str):
        value = value.strip().replace(",", "")
        if not value or value in {"-", "--", "N/A"}:
            return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(out):
        return None
    return out


def _as_int(value: Any) -> int | None:
    number = _as_float(value)
    if number is None:
        return None
    return int(round(number))


def _round(value: float | None, digits: int = 4) -> float | None:
    if value is None or not math.isfinite(value):
        return None
    return round(float(value), digits)


def _parse_cboe_date(value: Any) -> str | None:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = str(value or "").strip()
    if not text:
        return None
    for fmt in ("%d %B %Y", "%d %b %Y", "%Y-%m-%d", "%Y/%m/%d"):
        try:
            return datetime.strptime(text, fmt).date().isoformat()
        except ValueError:
            continue
    return text[:10] if len(text) >= 10 else None


def _ema(values: list[float], span: int) -> list[float]:
    if not values:
        return []
    alpha = 2.0 / (span + 1.0)
    out = [float(values[0])]
    for value in values[1:]:
        out.append(alpha * float(value) + (1.0 - alpha) * out[-1])
    return out


def _parse_cboe_daily_html(html: str) -> dict[str, Any]:
    soup = BeautifulSoup(html, "html.parser")

    date_iso = None
    date_input = soup.find("input", attrs={"placeholder": "yyyy/mm/dd"})
    if date_input is not None:
        date_iso = _parse_cboe_date(date_input.get("value"))

    pcr_ratio = None
    total_call_volume = None
    total_put_volume = None

    for table in soup.find_all("table"):
        rows = []
        for tr in table.find_all("tr"):
            cells = [cell.get_text(" ", strip=True) for cell in tr.find_all(["th", "td"])]
            if cells:
                rows.append(cells)
        if not rows:
            continue

        table_title = rows[0][0].strip().upper()
        if table_title == "RATIOS" or any("TOTAL PUT/CALL RATIO" in " ".join(row).upper() for row in rows):
            for row in rows:
                if len(row) >= 2 and row[0].strip().upper() == "TOTAL PUT/CALL RATIO":
                    pcr_ratio = _as_float(row[1])

        if table_title == "SUM OF ALL PRODUCTS" or "SUM OF ALL PRODUCTS" in table.get_text(" ", strip=True).upper():
            for row in rows:
                if len(row) >= 4 and row[0].strip().upper() == "VOLUME":
                    total_call_volume = _as_int(row[1])
                    total_put_volume = _as_int(row[2])

    if pcr_ratio is None:
        raise ValueError("TOTAL PUT/CALL RATIO not found")
    if total_call_volume is None or total_put_volume is None:
        raise ValueError("SUM OF ALL PRODUCTS volume row not found")

    return {
        "date": date_iso,
        "total_put_volume": total_put_volume,
        "total_call_volume": total_call_volume,
        "pcr_ratio": _round(pcr_ratio, 4),
    }


def _parse_cboe_daily_csv(text: str) -> dict[str, Any]:
    reader = csv.reader(StringIO(text))
    rows = [[cell.strip() for cell in row] for row in reader if any(cell.strip() for cell in row)]
    joined = "\n".join(",".join(row) for row in rows).upper()
    if "TOTAL PUT/CALL RATIO" not in joined:
        raise ValueError("Cboe daily CSV does not contain PCR rows")

    date_iso = None
    pcr_ratio = None
    total_call_volume = None
    total_put_volume = None
    in_sum_table = False
    for row in rows:
        if len(row) >= 2 and not date_iso:
            for cell in row:
                parsed = _parse_cboe_date(cell)
                if parsed:
                    date_iso = parsed
                    break
        if len(row) >= 2 and row[0].strip().upper() == "TOTAL PUT/CALL RATIO":
            pcr_ratio = _as_float(row[1])
        if row and row[0].strip().upper() == "SUM OF ALL PRODUCTS":
            in_sum_table = True
            continue
        if in_sum_table and len(row) >= 4 and row[0].strip().upper() == "VOLUME":
            total_call_volume = _as_int(row[1])
            total_put_volume = _as_int(row[2])
            break

    if pcr_ratio is None:
        raise ValueError("TOTAL PUT/CALL RATIO not found in CSV")
    return {
        "date": date_iso,
        "total_put_volume": total_put_volume,
        "total_call_volume": total_call_volume,
        "pcr_ratio": _round(pcr_ratio, 4),
    }


async def _fetch_html_for_date(date_iso: str | None = None, *, timeout: float = 12.0) -> dict[str, Any]:
    params = {"dt": date_iso} if date_iso else None
    async with httpx.AsyncClient(headers=_HEADERS, follow_redirects=True, timeout=timeout) as client:
        resp = await client.get(CBOE_PCR_PAGE_URL, params=params)
        resp.raise_for_status()
        payload = _parse_cboe_daily_html(resp.text)
        payload["source_url"] = str(resp.url)
        return payload


async def _fetch_csv_fallback(*, timeout: float = 12.0) -> dict[str, Any]:
    async with httpx.AsyncClient(headers=_HEADERS, follow_redirects=True, timeout=timeout) as client:
        resp = await client.get(CBOE_PCR_CSV_URL)
        resp.raise_for_status()
        payload = _parse_cboe_daily_csv(resp.text)
        payload["source_url"] = str(resp.url)
        return payload


async def _recent_pcr_history(latest: dict[str, Any], *, target_count: int = 5) -> list[dict[str, Any]]:
    latest_date = _parse_cboe_date(latest.get("date"))
    if latest_date is None:
        return [latest]

    out = [latest]
    seen = {latest_date}
    start = datetime.strptime(latest_date, "%Y-%m-%d").date()
    for days_back in range(1, 15):
        if len(out) >= target_count:
            break
        candidate = (start - timedelta(days=days_back)).isoformat()
        try:
            payload = await _fetch_html_for_date(candidate, timeout=8.0)
        except Exception:
            continue
        parsed_date = _parse_cboe_date(payload.get("date"))
        if not parsed_date or parsed_date in seen:
            continue
        seen.add(parsed_date)
        out.append(payload)
        await asyncio.sleep(0.05)

    out.sort(key=lambda row: str(row.get("date") or ""))
    return out


def pcr_to_temperature_score(pcr_ratio: float, history_3y: list[Any]) -> float:
    """Map PCR to a 0-100 sentiment score using a reversed percentile."""
    current = _as_float(pcr_ratio)
    if current is None:
        return 50.0

    values: list[float] = []
    for item in history_3y or []:
        value = item.get("pcr_ratio") if isinstance(item, dict) else item
        parsed = _as_float(value)
        if parsed is not None and parsed > 0:
            values.append(parsed)

    if len(values) >= 20:
        values.sort()
        less_equal = sum(1 for value in values if value <= current)
        percentile = less_equal / len(values) * 100.0
        return round(max(0.0, min(100.0, 100.0 - percentile)), 1)

    # Operational fallback when only the latest page is available:
    # below ~0.55 is call-heavy greed; above ~1.60 is protection-heavy fear.
    percentile = (current - 0.55) / (1.60 - 0.55) * 100.0
    return round(max(0.0, min(100.0, 100.0 - percentile)), 1)


def _mock_pcr_payload(reason: str) -> dict[str, Any]:
    pcr_ratio = 0.95
    return {
        "success": True,
        # date：UTC 日历日（美股 T+1 样本，非北京日）
        "date": (datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat(),
        "total_put_volume": 0,
        "total_call_volume": 0,
        "pcr_ratio": pcr_ratio,
        "pcr_5d_ema": pcr_ratio,
        "temperature_score": pcr_to_temperature_score(pcr_ratio, []),
        "source": "dev_sample:options_sentiment",
        "quality": "C",
        "note": f"T+1 delay; Cboe unavailable, mock fallback: {reason[:160]}",
        "history": [],
        "history_sample_count": 0,
        "is_fallback": True,
        "generated_at": _generated_at(),
    }


async def fetch_latest_pcr() -> dict[str, Any]:
    """Fetch latest Cboe total put/call ratio with T+1 delay."""
    global _PCR_CACHE

    now = time.time()
    if _PCR_CACHE and now - _PCR_CACHE[0] < CBOE_PCR_TTL_SEC:
        payload = _clone(_PCR_CACHE[1])
        payload["_cached"] = True
        payload["_cache_age_s"] = round(now - _PCR_CACHE[0], 2)
        return payload

    errors: list[str] = []
    source = "cboe_daily"
    try:
        latest = await _fetch_html_for_date(None, timeout=15.0)
        source_url = latest.get("source_url")
    except Exception as exc:  # noqa: BLE001
        errors.append(f"html: {type(exc).__name__}: {str(exc)[:160]}")
        latest = None
        source_url = None
        for days_back in range(1, 4):
            # 回退日期按 UTC 日历日（Cboe 美股交易日）
            fallback_date = (datetime.now(timezone.utc).date() - timedelta(days=days_back)).isoformat()
            try:
                latest = await _fetch_html_for_date(fallback_date, timeout=10.0)
                source_url = latest.get("source_url")
                errors.append(f"html_dt_fallback:{fallback_date}")
                break
            except Exception as dt_exc:  # noqa: BLE001
                errors.append(f"html_dt:{fallback_date}: {type(dt_exc).__name__}: {str(dt_exc)[:120]}")
        if latest is None:
            try:
                latest = await _fetch_csv_fallback(timeout=12.0)
                source_url = latest.get("source_url")
            except Exception as csv_exc:  # noqa: BLE001
                errors.append(f"csv: {type(csv_exc).__name__}: {str(csv_exc)[:160]}")
        if latest is None:
            if _PCR_CACHE:
                payload = _clone(_PCR_CACHE[1])
                payload["_cached"] = True
                payload["_stale"] = True
                payload["_note"] = "upstream failed; returning stale Cboe PCR cache"
                return payload
            return _mock_pcr_payload("; ".join(errors))

    history = await _recent_pcr_history(latest, target_count=5)
    ratios = [_as_float(row.get("pcr_ratio")) for row in history]
    ratios = [value for value in ratios if value is not None and value > 0]
    pcr_ratio = _as_float(latest.get("pcr_ratio")) or 0.0
    ema_values = _ema(ratios, span=5)
    score = pcr_to_temperature_score(pcr_ratio, history)

    payload = {
        "success": True,
        # date：Cboe 美股交易日，按 UTC 日历日
        "date": latest.get("date"),
        "total_put_volume": latest.get("total_put_volume"),
        "total_call_volume": latest.get("total_call_volume"),
        "pcr_ratio": _round(pcr_ratio, 4),
        "pcr_5d_ema": _round(ema_values[-1] if ema_values else pcr_ratio, 4),
        "temperature_score": score,
        "source": source,
        "source_url": source_url,
        "quality": "A-" if latest.get("total_put_volume") and latest.get("total_call_volume") else "B",
        "note": "T+1 delay",
        "history": history,
        "history_sample_count": len(history),
        "score_method": "3y_reversed_percentile" if len(history) >= 20 else "band_fallback_short_history",
        "is_fallback": False,
        "generated_at": _generated_at(),
    }
    _PCR_CACHE = (time.time(), _clone(payload))
    payload["_cached"] = False
    payload["_cache_age_s"] = 0.0
    return payload


__all__ = [
    "CBOE_PCR_URL",
    "fetch_latest_pcr",
    "pcr_to_temperature_score",
]
