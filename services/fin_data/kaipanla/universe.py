"""Read-only A-share denominator and observed coverage, never a completeness claim.

The stock master establishes identity, not Kaipanla feature availability. There
is currently no verified full-run manifest for either inventory or features;
pool hits therefore remain observations even when every row is present.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
import hashlib
import json
import re
import time

from core.a_share_master import DEFAULT_MIN_A_LISTED_ROWS, normalize_a_equity_row

from .analysis import SECTIONS, _feature, _scope_gaps, _section
from .registry import DATASETS, validate_date, validate_scope
from .service import TZ
from .store import dumps

MAX_MASTER_ROWS = 20000
MAX_MASTER_AGE_DAYS = 7
MAX_SNAPSHOTS = 20000
MAX_SNAPSHOT_BYTES = 8 * 1024 * 1024
MAX_SCAN_BYTES = 512 * 1024 * 1024
MAX_OBSERVATION_ROWS = 2_000_000
MAX_SCOPE_DIAGNOSTICS = 100
MARKETS = ("SH", "SZ", "BJ")
# These guards only reject known incompatible security families. Membership in
# a_stock_basic and normalization remain mandatory; a code regex is no master.
EQUITY_CODES = {
    "SH": re.compile(r"(?:600|601|603|605|688|689)\d{3}"),
    "SZ": re.compile(r"(?:000|001|002|003|300|301|302)\d{3}"),
    "BJ": re.compile(r"(?:92\d{4}|[48]\d{5})"),
}
SCOPE_NOTE = ("分母为本地股票主档当前沪深京上市及暂停上市股票；当前名单不等于历史时点名单。"
              "数量门槛和池中命中均不是全市场完整性证明；缺失特征保持未知，不解释为该股票没有此特征。")


def _timestamp(value):
    try:
        parsed = value if isinstance(value, datetime) else datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        return parsed.replace(tzinfo=TZ) if parsed.tzinfo is None else parsed.astimezone(TZ)
    except (TypeError, ValueError, OverflowError):
        return None


def load_a_share_universe(store, day, *, now=None):
    """Load a bounded current stock-master inventory for collection planning.

    ready_for_collection permits building a queue against that explicit current
    inventory. It never certifies historical membership or analysis coverage.
    """
    validate_date(day)
    if day is None:
        raise ValueError("date_required")
    target = date.fromisoformat(day)
    now = time.time() if now is None else now
    result = {"available": False, "ready_for_collection": False, "certified": False,
              "data_date": day, "basis": "a_stock_basic_current_listed_and_paused",
              "statuses": ["L", "P"], "markets": list(MARKETS), "stocks": [], "fingerprint": None,
              "reason_codes": [], "certification_reasons": ["stock_master_full_run_manifest_missing"],
              "manifest_status": "not_recorded", "scope_note": SCOPE_NOTE,
              "minimum_sanity_rows": DEFAULT_MIN_A_LISTED_ROWS, "candidate_count": 0, "rejected_rows": 0,
              "oldest_cached_at": None, "newest_cached_at": None}
    conn = store.connect()
    try:
        try:
            rows = conn.execute("SELECT ts_code,name,list_status,cached_at FROM a_stock_basic ORDER BY ts_code LIMIT ?",
                                (MAX_MASTER_ROWS + 1,)).fetchall()
        except Exception:
            result.update(status="unavailable", reason_codes=["stock_master_unavailable"])
            return result
    finally:
        conn.close()
    reasons, stocks, seen, freshness, rejected = set(), [], set(), [], 0
    if len(rows) > MAX_MASTER_ROWS:
        reasons.add("stock_master_read_budget_exceeded")
        rows = rows[:MAX_MASTER_ROWS]
    for raw in rows:
        row = dict(raw)
        status = str(row.get("list_status") or "").strip().upper()
        if status == "D":
            continue
        if status not in {"L", "P"}:
            reasons.add("stock_master_identity_invalid")
            rejected += 1
            continue
        raw_code = str(row.get("ts_code") or "").strip().upper()
        normalized = normalize_a_equity_row(row)
        if (normalized is None or normalized["ts_code"] != raw_code
                or not re.fullmatch(r"\d{6}\.(SH|SZ|BJ)", raw_code)
                or not EQUITY_CODES[normalized["market"]].fullmatch(normalized["code"])
                or not normalized.get("name") or normalized["code"] in seen):
            reasons.add("stock_master_identity_invalid")
            rejected += 1
            continue
        seen.add(normalized["code"])
        cached = _timestamp(row.get("cached_at"))
        if cached is None:
            reasons.add("stock_master_freshness_unknown")
        else:
            freshness.append(cached.isoformat())
            age = (target - cached.date()).days
            if cached.date() > target:
                reasons.add("stock_master_after_target_date")
            if age > MAX_MASTER_AGE_DAYS or now - cached.timestamp() > MAX_MASTER_AGE_DAYS * 86400:
                reasons.add("stock_master_stale")
            if cached.timestamp() > now + 300:
                reasons.add("stock_master_future_timestamp")
        stocks.append({"symbol": normalized["code"], "code": normalized["code"],
                       "ts_code": normalized["ts_code"], "market": normalized["market"],
                       "name": normalized["name"], "list_status": status,
                       "cached_at": cached.isoformat() if cached else None})
    stocks.sort(key=lambda item: item["ts_code"])
    if len(stocks) < DEFAULT_MIN_A_LISTED_ROWS:
        reasons.add("stock_master_below_sanity_threshold")
    if set(item["market"] for item in stocks) != set(MARKETS):
        reasons.add("stock_master_market_missing")
    if not stocks:
        reasons.add("stock_master_empty")
    # Fingerprint only identities/statuses, not refresh timestamps: unchanged
    # inventories stay resumable across a routine master refresh.
    fingerprint = hashlib.sha256(dumps([[s["ts_code"], s["name"], s["list_status"]] for s in stocks]).encode()).hexdigest() if stocks else None
    result.update(available=bool(stocks), status="uncertified" if stocks else "unavailable",
                  ready_for_collection=bool(stocks) and not reasons, stocks=stocks, fingerprint=fingerprint,
                  candidate_count=len(stocks), rejected_rows=rejected, reason_codes=sorted(reasons),
                  oldest_cached_at=min(freshness) if freshness else None,
                  newest_cached_at=max(freshness) if freshness else None)
    return result


def _required_features():
    return {key: set(features or {key}) for key, (_, features) in SECTIONS.items()}


def _scan_snapshots(store, day, universe, now):
    """One bounded SQL stream and one parse per snapshot, independent of stocks."""
    observed = {stock["symbol"]: set() for stock in universe}
    scope_counts = {symbol: 0 for symbol in observed}
    scopes, unknown_symbols, issues = [], set(), set()
    byte_count = row_count = snapshot_count = 0
    scope_diagnostic_total = 0
    start = datetime.fromisoformat(day).replace(tzinfo=TZ)
    conn = store.connect()
    try:
        try:
            cursor = conn.execute("""SELECT s.dataset,s.scope_key,s.payload_json,s.fetched_at,i.result_state,i.reason_code
                FROM kaipanla_snapshots s LEFT JOIN kaipanla_ingestion i ON s.cache_key=i.cache_key
                WHERE s.dataset<>'tags' AND (s.requested_date=? OR
                  (s.dataset='stock_plates' AND s.requested_date IS NULL AND s.fetched_at>=? AND s.fetched_at<?))
                ORDER BY s.dataset,s.scope_key LIMIT ?""",
                                  (day, start.timestamp(), (start + timedelta(days=1)).timestamp(), MAX_SNAPSHOTS + 1))
            for raw in cursor:
                snapshot_count += 1
                if snapshot_count > MAX_SNAPSHOTS:
                    issues.add("snapshot_read_budget_exceeded")
                    break
                record = dict(raw)
                dataset, scope = record["dataset"], record["scope_key"]
                body = record["payload_json"]
                try:
                    size = len(body.encode()) if isinstance(body, str) else len(body)
                    byte_count += size
                    if size > MAX_SNAPSHOT_BYTES or byte_count > MAX_SCAN_BYTES:
                        issues.add("snapshot_byte_budget_exceeded")
                        break
                    validate_scope(dataset, scope)
                    payload = json.loads(body)
                    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
                        raise ValueError("snapshot_shape_invalid")
                    if payload.get("source", "kaipanla") != "kaipanla":
                        raise ValueError("snapshot_source_mismatch")
                    if payload.get("scope", scope) != scope:
                        raise ValueError("snapshot_scope_mismatch")
                    dateless_plates = dataset == "stock_plates" and payload.get("data_date") is None
                    if dateless_plates:
                        if datetime.fromtimestamp(record["fetched_at"], TZ).date().isoformat() != day:
                            raise ValueError("snapshot_date_mismatch")
                    elif payload.get("data_date") != day:
                        raise ValueError("snapshot_date_mismatch")
                    row_count += len(payload["items"])
                    if row_count > MAX_OBSERVATION_ROWS:
                        issues.add("observation_row_budget_exceeded")
                        break
                    entry = {"dataset": dataset, "scope": scope, "available": True,
                             "metadata": {key: value for key, value in payload.items() if key != "items"},
                             "fetched_at": record["fetched_at"], "last_attempt_status": record["result_state"]}
                    gaps = _scope_gaps(entry, day, now)
                    if dataset in {"stock_profile", "stock_plates"}:
                        feature = dataset
                        section = "valuation" if dataset == "stock_profile" else "themes"
                    else:
                        feature = _feature(dataset, scope)
                        section = _section(dataset, scope)
                except (ValueError, TypeError, KeyError, StopIteration, OverflowError):
                    issues.add("invalid_snapshot_excluded")
                    scope_diagnostic_total += 1
                    if len(scopes) < MAX_SCOPE_DIAGNOSTICS:
                        scopes.append({"dataset": dataset, "scope": scope, "status": "excluded",
                                       "reason_codes": ["snapshot_invalid_or_date_mismatched"]})
                    continue
                matched = set()
                for item in payload["items"]:
                    symbol = item.get("symbol") if isinstance(item, dict) else None
                    if symbol in observed:
                        matched.add(symbol)
                    elif isinstance(symbol, str):
                        unknown_symbols.add(symbol)
                for symbol in matched:
                    observed[symbol].add(feature)
                    scope_counts[symbol] += 1
                scope_diagnostic_total += 1
                if len(scopes) < MAX_SCOPE_DIAGNOSTICS:
                    scopes.append({"dataset": dataset, "scope": scope, "section": section, "feature": feature,
                                   "status": "observed_uncertified", "observed_stocks": len(matched),
                                   "is_complete": payload.get("is_complete"), "semantic_status": payload.get("semantic_status"),
                                   "reason_codes": sorted(set(gaps) | {"feature_full_run_manifest_missing"})})
        except Exception:
            issues.add("snapshot_store_unavailable")
    finally:
        conn.close()
    return {"observed": observed, "scope_counts": scope_counts, "scopes": scopes,
            "snapshot_count": min(snapshot_count, MAX_SNAPSHOTS), "scan_bytes": byte_count,
            "observation_rows": row_count, "outside_universe_count": len(unknown_symbols), "issues": sorted(issues),
            "scope_diagnostic_total": scope_diagnostic_total,
            "truncated": bool(issues & {"snapshot_read_budget_exceeded", "snapshot_byte_budget_exceeded",
                                        "observation_row_budget_exceeded", "snapshot_store_unavailable"})}


def coverage_report(store, day, *, limit=50, offset=0, now=None):
    """Compare same-date feature observations against current A-share identities.

    All certification counters remain zero until a verified full-universe run
    manifest is implemented. Neither payload flags nor enough hits replace it.
    """
    if type(limit) is not int or not 1 <= limit <= 100 or type(offset) is not int or offset < 0:
        raise ValueError("invalid_pagination")
    now = time.time() if now is None else now
    master = load_a_share_universe(store, day, now=now)
    scan = _scan_snapshots(store, day, master["stocks"], now) if master["available"] else {
        "observed": {}, "scope_counts": {}, "scopes": [], "issues": [], "snapshot_count": 0,
        "scan_bytes": 0, "observation_rows": 0, "outside_universe_count": 0, "truncated": False,
        "scope_diagnostic_total": 0}
    requirements = _required_features()
    stocks = master["stocks"]
    markets = {market: {"denominator": 0, "observed": 0, "missing": 0, "certified": 0} for market in MARKETS}
    for stock in stocks:
        counts = markets[stock["market"]]
        counts["denominator"] += 1
        counts["observed" if scan["observed"].get(stock["symbol"]) else "missing"] += 1
    items = []
    for stock in stocks[offset:offset + limit]:
        features = scan["observed"].get(stock["symbol"], set())
        items.append({**stock, "status": "observed_uncertified" if features else "not_observed",
                      "ready": False, "certified": False, "observed_features": sorted(features),
                      "observed_sections": [key for key, needed in requirements.items() if needed & features
                                            or (key == "valuation" and "stock_profile" in features)
                                            or (key == "themes" and "stock_plates" in features)],
                      "missing_sections": [key for key, needed in requirements.items() if not needed <= features],
                      "unknown_features": sorted(set().union(*requirements.values()) - features),
                      "observed_scope_count": scan["scope_counts"].get(stock["symbol"], 0),
                      "reason_codes": ["feature_full_run_manifest_missing"] + ([] if features else ["stock_not_observed"] )})
    observed_count = sum(counts["observed"] for counts in markets.values())
    master_summary = {key: value for key, value in master.items() if key != "stocks"}
    return {"schema_version": 1, "analysis_name": "全A股特色数据覆盖监控", "data_date": day,
            "status": "uncertified" if master["available"] else "unavailable", "ready": False,
            "basis": "current_a_share_master", "full_market": False, "universe_complete": False,
            "scope_note": SCOPE_NOTE, "universe": master_summary,
            "coverage": {"denominator": len(stocks) if master["available"] else None,
                         "denominator_status": master["status"], "observed_stocks": observed_count,
                         "missing_stocks": len(stocks) - observed_count if master["available"] else None,
                         "certified_stocks": 0, "per_market": markets,
                         "observation_basis": "scan_lower_bound" if scan["truncated"] else "same_day_observed_rows",
                         "outside_universe_count": scan["outside_universe_count"]},
            "reason_codes": sorted(set(master["reason_codes"] + master["certification_reasons"] + scan["issues"]
                                       + ["feature_full_run_manifest_missing"])),
            "support_status": {"CN": "observations_only" if master["available"] else "unavailable",
                               "HK": "not_verified", "US": "not_verified"},
            "scan": {key: scan[key] for key in ("snapshot_count", "scan_bytes", "observation_rows", "issues", "truncated")},
            "scope_diagnostics": scan["scopes"], "scope_diagnostic_total": scan["scope_diagnostic_total"],
            "scope_diagnostics_truncated": scan["scope_diagnostic_total"] > len(scan["scopes"]),
            "total_matches": len(stocks), "offset": offset,
            "returned_count": len(items), "next_offset": offset + len(items) if offset + len(items) < len(stocks) else None,
            "items": items}
