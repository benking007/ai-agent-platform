"""个股深度分析：以一只 A 股为入口的结构化研究证据，只读已采集数据。"""
from __future__ import annotations

from datetime import datetime
import time

from .registry import DATASETS, RANKED_DATASETS, TAG_NAMES, validate_date, validate_scope
from .service import TZ, calendar_date, configured_scopes

SECTIONS = {
    "valuation": ("估值特征", {"7", "19"}),
    "growth": ("业绩与成长", {"13", "69"}),
    "income": ("股息特征", {"8"}),
    "institution": ("机构持仓", {"20"}),
    "foreign_holding": ("外资持股", {"66"}),
    "innovation": ("研发投入", {"21"}),
    "momentum": ("价格强弱", {"16", "17"}),
    "themes": ("题材观察", {"3", "9"}),
    "dragon_tiger": ("龙虎榜观察", set()),
    "auction": ("竞价观察", set()),
}


def _section(dataset, scope):
    if dataset == "stock_profile":
        return "valuation"
    if dataset in {"auction", "dragon_tiger"}:
        return dataset
    tag_id = scope.split(":")[1] if dataset == "tag_stocks" else "20" if dataset == "institution_ranking" else "3"
    return next(key for key, (_, tags) in SECTIONS.items() if tag_id in tags)


def _feature(dataset, scope):
    if dataset == "stock_profile":
        return "stock_profile"
    if dataset in {"auction", "dragon_tiger"}:
        return dataset
    return scope.split(":")[1] if dataset == "tag_stocks" else "20" if dataset == "institution_ranking" else "3"


def _scope_gaps(entry, day, now):
    """Pagination completeness alone never establishes the source universe.

    ``universe_complete`` is a collector-owned, verified coverage assertion.
    Current anonymous pool collectors deliberately leave it unset. Neither a
    matching stock nor the pool's Count is a substitute for that assertion.
    """
    if not entry["available"]:
        return [entry.get("reason_code") or "snapshot_unavailable"]
    meta = entry["metadata"]
    gaps = []
    if meta.get("data_date") != day:
        gaps.append("snapshot_date_mismatch")
    if meta.get("is_complete") is not True:
        gaps.append("pagination_completeness_unverified")
    if entry["dataset"] in RANKED_DATASETS:
        total, count = meta.get("upstream_total"), meta.get("row_count")
        if type(total) is not int or type(count) is not int or count < 0 or total != count:
            gaps.append("pagination_count_unverified")
    if meta.get("universe_complete") is not True:
        gaps.append("universe_coverage_unverified")
    if meta.get("semantic_status") != "verified" or meta.get("semantic_warnings"):
        gaps.append("field_contract_unverified")
    if not meta.get("evidence_ids"):
        gaps.append("coverage_evidence_missing")
    if now - entry["fetched_at"] > DATASETS[entry["dataset"]].ttl:
        gaps.append("cache_expired")
    if entry["last_attempt_status"] != "healthy":
        gaps.append("latest_collection_not_healthy")
    return gaps


def _completeness(observations, day, now, names):
    """Check the complete analysis contract, independently of display filters."""
    complete, missing = [], []
    for key, (_, tags) in SECTIONS.items():
        section_missing = []
        for feature in sorted(tags or {key}):
            candidates = [entry for entry in observations if _section(entry["dataset"], entry["scope"]) == key
                          and _feature(entry["dataset"], entry["scope"]) == feature]
            diagnostics = [{"ref": f"{entry['dataset']}/{entry['scope']}", "reason_codes": _scope_gaps(entry, day, now)}
                           for entry in candidates]
            if not any(not item["reason_codes"] for item in diagnostics):
                section_missing.append({"section": key, "feature": feature,
                                        "reason_codes": sorted({reason for item in diagnostics for reason in item["reason_codes"]})
                                        if diagnostics else ["not_configured"], "scope_diagnostics": diagnostics})
        if section_missing:
            missing.extend(section_missing)
        else:
            complete.append(key)
    # A syntactically valid six-digit input is not verified stock identity.
    if len(names) != 1:
        missing.append({"section": "identity", "feature": "stock_identity",
                        "reason_codes": ["stock_name_conflict" if names else "stock_identity_unverified"],
                        "scope_diagnostics": []})
    return {"status": "incomplete" if missing else "complete", "required_sections": list(SECTIONS),
            "complete_sections": complete, "missing_sections": [key for key in SECTIONS if key not in complete],
            "missing_reasons": missing}


def deep_analysis(store, symbol, requested_date=None, *, plate_id=None, section=None, now=None):
    validate_scope("auction", symbol)
    validate_date(requested_date)
    if plate_id is not None:
        validate_scope("tags", plate_id)
    if section is not None and section not in SECTIONS:
        raise ValueError("unknown_analysis_section")
    now = time.time() if now is None else now
    day = requested_date or calendar_date(store, now=datetime.fromtimestamp(now, TZ), deadline_hour=16)
    if day is None:
        return {"available": False, "ready": False, "has_evidence": False, "status": "not_ready", "reason_code": "calendar_unavailable",
                "symbol": symbol, "message": "交易日历不可用，请显式指定分析日期", "sections": []}
    pools = [(d, s) for d, s in configured_scopes() if d not in {"tags", "auction", "dragon_tiger"}]
    discover = getattr(store, "related_stock_scopes", None)
    related, discovery = discover(symbol, day) if discover else ([], {"certified": False, "reason_code": "scope_discovery_unavailable"})
    pools = list(dict.fromkeys(pools + related))
    # Direct stock snapshots can exist after an explicit/manual collection even
    # when this symbol is not in the daily auction watch list.
    scopes = pools + [("dragon_tiger", "market"), ("auction", symbol), ("stock_profile", symbol)]
    wanted = [section] if section else list(SECTIONS)
    observations = store.stock_observations(scopes, symbol, day)
    same_day = [entry for entry in observations if entry["available"] and entry["metadata"].get("data_date") == day]
    names = {row["name"].strip() for entry in same_day for row in entry["items"]
             if isinstance(row.get("name"), str) and row["name"].strip()}
    completeness = _completeness(observations, day, now, names)
    ready = completeness["status"] == "complete"
    matched_scopes = sum(bool(entry["items"]) for entry in same_day)
    usable_scopes = len(same_day)
    results, warnings = [], set()
    for key in wanted:
        group = [item for item in observations if _section(item["dataset"], item["scope"]) == key
                 and (plate_id is None or item["dataset"] in {"auction", "dragon_tiger", "stock_profile"} or item["scope"].split(":")[0] == plate_id)]
        evidence, checked, incomplete, unavailable = [], [], [], []
        diagnostics = []
        group_warnings = set()
        for entry in group:
            ref = f"{entry['dataset']}/{entry['scope']}"
            if not entry["available"]:
                unavailable.append({"ref": ref, "status": entry["last_attempt_status"], "reason_code": entry["reason_code"]})
                continue
            meta = entry["metadata"]
            if meta.get("data_date") != day:
                group_warnings.add("snapshot_date_mismatch")
                unavailable.append({"ref": ref, "status": "failed", "reason_code": "snapshot_date_mismatch"})
                continue
            checked.append(ref)
            if meta.get("is_complete") is not True:
                incomplete.append(ref)
            if now - entry["fetched_at"] > DATASETS[entry["dataset"]].ttl:
                group_warnings.add("cache_expired")
            if entry["last_attempt_status"] not in {"healthy", "partial"}:
                group_warnings.add("last_attempt_failed_using_snapshot")
            diagnostics.append({"ref": ref, "semantic_status": meta.get("semantic_status"),
                                "semantic_warnings": meta.get("semantic_warnings", []),
                                "reason_codes": _scope_gaps(entry, day, now)})
            if not entry["items"]:
                continue
            # Pool-wide schema warnings belong to coverage diagnostics. They
            # describe this stock only when a row actually matches the stock.
            group_warnings.update(meta.get("semantic_warnings", []))
            rows = entry["items"]
            evidence_item = {"ref": ref, "dataset": entry["dataset"], "scope": entry["scope"],
                             "data_date": meta["data_date"], "fetched_at": datetime.fromtimestamp(entry["fetched_at"], TZ).isoformat(),
                             "query_mode": meta.get("query_mode"), "is_complete": meta.get("is_complete"),
                             "semantic_status": meta.get("semantic_status"), "warnings": meta.get("semantic_warnings", []),
                             "evidence_ids": meta.get("evidence_ids", [])}
            if entry["dataset"] == "auction":
                prices = [row["price"] for row in rows if isinstance(row.get("price"), (float, int))]
                evidence_item["auction"] = {"record_count": len(rows), "first_label": rows[0].get("time_label"),
                                             "last_label": rows[-1].get("time_label"),
                                             "min_price": min(prices) if prices else None, "max_price": max(prices) if prices else None,
                                             "note": "按原始记录观察，重复分钟标签不合成为分钟线。"}
            else:
                row = rows[0]
                evidence_item.update(metrics=row.get("metrics") or {k: row[k] for k in ("price", "change_pct", "turnover") if k in row},
                                     field_schema=meta.get("field_schema", []), theme_text=row.get("theme_text"),
                                     institution_context=meta.get("institution_context"))
                if entry["dataset"] == "tag_stocks":
                    tag_id = entry["scope"].split(":")[1]
                    evidence_item.update(tag_id=tag_id, tag_name=(meta.get("selected_tag") or {}).get("TSZB_N", TAG_NAMES[tag_id]))
            evidence.append(evidence_item)
        if unavailable:
            group_warnings.add("scopes_unavailable")
        if incomplete:
            group_warnings.add("coverage_not_verified_complete")
        if not group:
            group_warnings.add("not_configured")
        section_complete = key in completeness["complete_sections"]
        displayed_complete = section_complete and any(not item["reason_codes"] for item in diagnostics)
        status = "observed" if evidence else "not_observed_in_verified_universe" if displayed_complete else "not_observed_in_checked_scopes" if checked and not unavailable and not incomplete else "unknown"
        if status not in {"observed", "not_observed_in_verified_universe"}:
            group_warnings.add("absence_not_global_evidence")
        warnings.update(group_warnings)
        results.append({"key": key, "title": SECTIONS[key][0], "status": status,
                        "coverage": {"expected_scopes": len(group), "checked_scopes": checked,
                                     "incomplete_scopes": incomplete, "unavailable_scopes": unavailable,
                                     "universe_verified": displayed_complete, "diagnostics": diagnostics},
                        "warnings": sorted(group_warnings), "evidence": evidence})
    if len(names) > 1:
        warnings.add("stock_name_conflict")
    return {"schema_version": 2, "analysis_name": "个股深度分析", "analysis_kind": "structured_research_evidence",
            "available": ready, "ready": ready, "has_evidence": matched_scopes > 0,
            "status": "ready" if ready else "not_ready", "reason_code": None if ready else "analysis_coverage_incomplete",
            "completeness": completeness,
            "stock": {"symbol": symbol, "market": "CN", "name": next(iter(names)) if len(names) == 1 else None, "observed_names": sorted(names)},
            "requested_date": requested_date, "data_date": day, "checked_at": datetime.fromtimestamp(now, TZ).isoformat(),
            "scope_discovery": discovery,
            "scope_note": "仅在全部必需维度的同日覆盖、分页和字段口径均核验通过后提供完整分析；样本命中仅作采集诊断。",
            "coverage": {"expected_scopes": len(scopes), "available_scopes": usable_scopes, "matched_scopes": matched_scopes,
                         "full_market": ready, "basis": "verified_universe" if ready else "configured_scopes"},
            "warnings": sorted(warnings), "sections": results,
            "report_usage": "可按 Bot 的角色约定和研究框架组织报告。" if ready else "覆盖不完整，禁止作为完整个股深度分析报告；sections 仅用于定位采集缺口。"}
