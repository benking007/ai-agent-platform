"""Business and monitoring APIs use persisted data; collection is a separate job."""
from __future__ import annotations

import hashlib

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from .health import monitor
from .analysis import deep_analysis
from .registry import DATASETS, PLANNED, TAG_NAMES, validate_date
from .service import get_service
from .service import calendar_date
from .universe import coverage_report
from .full_market import queue_status
from .store import dumps

router = APIRouter(prefix="/api/v1/kaipanla", tags=["kaipanla"])


@router.get("/monitor", summary="数据接入健康监控 API")
def ingestion_monitor(limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0, le=30000),
                       date: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$")):
    """Read-only source health for operators and monitoring bots. No upstream requests."""
    try:
        validate_date(date)
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"ready": False, "reason_code": str(exc)})
    try:
        report = monitor(get_service().store, expected_date=date)
        items = report["datasets"][offset:offset + limit]
        scopes = {(item["dataset"], item["scope"]) for item in items}
        report["scoped_expected_data_date"] = report.get("expected_data_date")
        day = date or calendar_date(get_service().store, deadline_hour=16)
        report["expected_data_date"] = day
        if day:
            market = coverage_report(get_service().store, day, limit=1)
            queue = queue_status(get_service().store, day)
            report["market_coverage"] = {key: market[key] for key in ("status", "ready", "data_date", "coverage", "reason_codes", "support_status", "scan")}
            report["full_market_collection"] = {key: queue.get(key) for key in ("status", "reason_code", "stock_count", "completed_stocks", "total_tasks", "succeeded_tasks", "failed_tasks", "remaining_tasks", "blocked_tasks", "retryable_failed_tasks", "nonretryable_failed_tasks", "collection_complete", "analysis_ready")}
            report["ready"] = report["ready"] and market["ready"]
            report["health"]["scoped_collection"] = report["health"]["collection"]
            report["health"]["collection"] = {"status": queue["status"], "ready": queue["collection_complete"],
                "basis": "frozen_a_share_inventory", "datasets": ["stock_profile", "stock_plates", "auction"]}
            report["collection_ready"] = queue["collection_complete"]
            report["health"]["analysis"]["ready"] = report["ready"]
            if not report["ready"]:
                report["health"]["analysis"].update(status="not_ready", reason_code="full_a_share_coverage_uncertified")
            report["status"], report["status_scope"] = queue["status"], "full_a_share_collection"
            report["counts_scope"] = "configured_feature_scopes"
            if queue.get("failed_tasks") or queue.get("status") in {"blocked", "scope_changed"}:
                code = queue.get("reason_code") or "full_market_collection_failed"
                report["alerts"].append({"incident_key": hashlib.sha256(dumps(["full_a_share", code]).encode()).hexdigest()[:20],
                                         "dataset": "stock_deep_analysis", "scope": "full_a_share_collection",
                                         "severity": "critical", "code": code, "action": "inspect_full_market_collection"})
            report["state_token"] = hashlib.sha256(dumps([report["state_token"], market["reason_codes"],
                market["coverage"]["denominator"], queue.get("status"), queue.get("failed_tasks"),
                queue.get("collection_complete")]).encode()).hexdigest()
        return {**report, "datasets": items,
                "alerts": [a for a in report["alerts"] if (a["dataset"], a["scope"]) in scopes or a["dataset"] == "stock_deep_analysis"],
                "offset": offset, "limit": limit, "total_matches": len(report["datasets"]),
                "returned_count": len(items),
                "next_offset": offset + len(items) if offset + len(items) < len(report["datasets"]) else None}
    except ValueError as exc:
        return JSONResponse(status_code=503, content={"ready": False, "status": "failed", "reason_code": "invalid_scope_config", "message": str(exc)})
    except Exception:
        return JSONResponse(status_code=503, content={"ready": False, "status": "failed", "reason_code": "monitor_store_unavailable"})


@router.get("/capabilities")
def capabilities():
    return {"source": "kaipanla", "datasets": [{"dataset": spec.key, "label": spec.label, "integration_status": "implemented", "definition_source": spec.source} for spec in DATASETS.values()],
            "tag_ids": [{"tag_id": key, "label": value, "availability": "per_plate_live_config", "anonymous_sample_verified": key not in {"9", "17"}, "query_mode": "tag_pool_base_order"} for key, value in TAG_NAMES.items()],
            "analysis_api": {"name": "个股深度分析 API", "path": "/api/v1/kaipanla/stock-deep-analysis", "market": "CN",
                             "availability": "requires_verified_complete_coverage",
                             "sample_data_is_analysis_ready": False},
            "health_api": {"name": "健康监控 API", "path": "/api/v1/kaipanla/monitor"},
            "target_markets": {"CN": "full_a_share_universe_required", "HK": "not_verified", "US": "not_verified"},
            "unavailable_capabilities": PLANNED}


def read(dataset, scope, day=None):
    try:
        return get_service().read(dataset, scope, day)
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"error": str(exc)})
    except Exception:
        return JSONResponse(status_code=503, content={"available": False, "error": "store_unavailable"})


def page_snapshot(payload, *, limit, offset, symbol, include_raw):
    if not isinstance(payload, dict) or not payload.get("available"):
        return payload
    items = payload["items"]
    if symbol:
        items = [item for item in items if item["symbol"] == symbol]
    total = len(items)
    selected = items[offset:offset + limit]
    if not include_raw:
        selected = [{key: value for key, value in row.items() if key not in {"raw_row", "raw_tag_row"}} for row in selected]
    return {**payload, "items": selected, "offset": offset, "limit": limit,
            "total_matches": total, "returned_count": len(selected),
            "next_offset": offset + len(selected) if offset + len(selected) < total else None}


@router.get("/tags")
def tags(plate_id: str = Query(..., pattern=r"^8\d{5}$")):
    return read("tags", plate_id)


@router.get("/sector-members")
def members(plate_id: str = Query(..., pattern=r"^8\d{5}$"), date: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$")):
    """Most-authentic ranking scope, not the full sector constituent universe."""
    return read("members", plate_id, date)


@router.get("/institution-ranking")
def institution_ranking(plate_id: str = Query(..., pattern=r"^8\d{5}$"), date: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$"),
                        limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0, le=30000),
                        symbol: str | None = Query(None, pattern=r"^\d{6}$"), include_raw: bool = False):
    """Institution sorting only. Unverified additional columns remain raw_row."""
    return page_snapshot(read("institution_ranking", plate_id, date), limit=limit, offset=offset, symbol=symbol, include_raw=include_raw)


@router.get("/auction")
def auction(symbol: str = Query(..., pattern=r"^\d{6}$"), date: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$")):
    return read("auction", symbol, date)


@router.get("/stock-profile", summary="个股盘口与公开估值字段")
def stock_profile(symbol: str = Query(..., pattern=r"^\d{6}$"), date: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$")):
    """Cached individual-stock response; unverified definitions stay explicit."""
    result = read("stock_profile", symbol, date)
    if isinstance(result, dict) and result.get("available"):
        result = {**result, "items": [{key: value for key, value in row.items() if key != "raw_row"} for row in result["items"]]}
        result.pop("raw_payload", None)
    return result


@router.get("/stock-plates", summary="个股相关板块观察")
def stock_plates(symbol: str = Query(..., pattern=r"^\d{6}$"),
                 limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0, le=30000)):
    """Current observation only: no fabricated historical date or completeness."""
    result = read("stock_plates", symbol)
    if isinstance(result, dict):
        result = dict(result)
        result.pop("raw_payload", None)
    return page_snapshot(result, limit=limit, offset=offset, symbol=None, include_raw=False)


@router.get("/coverage", summary="全A股特色数据覆盖监控")
def market_coverage(date: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
                    limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0, le=30000)):
    """Compare all current listed/paused A shares with observed research data; never fetch upstream."""
    try:
        store = get_service().store
        day = date or calendar_date(store, deadline_hour=16)
        if day is None:
            return JSONResponse(status_code=503, content={"ready": False, "reason_code": "calendar_unavailable"})
        return {**coverage_report(store, day, limit=limit, offset=offset), "collection": queue_status(store, day)}
    except ValueError as exc:
        return JSONResponse(status_code=400, content={"ready": False, "reason_code": str(exc)})
    except Exception:
        return JSONResponse(status_code=503, content={"ready": False, "reason_code": "coverage_store_unavailable"})


@router.get("/tag-stocks")
def tag_stocks(plate_id: str = Query(..., pattern=r"^8\d{5}$"),
               tag_id: str = Query(..., pattern=r"^\d{1,2}$"),
               date: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$"),
               limit: int = Query(50, ge=1, le=100), offset: int = Query(0, ge=0, le=30000),
               symbol: str | None = Query(None, pattern=r"^\d{6}$"), include_raw: bool = False):
    """Cached tag pool with header-aligned values; base ordering, no threshold screen."""
    return page_snapshot(read("tag_stocks", f"{plate_id}:{tag_id}", date), limit=limit, offset=offset, symbol=symbol, include_raw=include_raw)


@router.get("/dragon-tiger")
def dragon_tiger(date: str = Query(..., pattern=r"^\d{4}-\d{2}-\d{2}$")):
    return read("dragon_tiger", "market", date)


@router.get("/stock-deep-analysis", summary="个股深度分析 API")
def stock_deep_analysis(symbol: str = Query(..., pattern=r"^\d{6}$"),
                        date: str | None = Query(None, pattern=r"^\d{4}-\d{2}-\d{2}$"),
                        plate_id: str | None = Query(None, pattern=r"^8\d{5}$"), section: str | None = None,
                        limit: int = Query(10, ge=1, le=10), offset: int = Query(0, ge=0, le=100)):
    """A-share research evidence, cached only. Coverage and missing data stay explicit."""
    try:
        result = deep_analysis(get_service().store, symbol, date, plate_id=plate_id, section=section)
        if result.get("reason_code") == "calendar_unavailable":
            return JSONResponse(status_code=503, content=result)
        sections = result["sections"][offset:offset + limit]
        return {**result, "sections": sections, "offset": offset, "limit": limit,
                "total_matches": len(result["sections"]), "returned_count": len(sections),
                "next_offset": offset + len(sections) if offset + len(sections) < len(result["sections"]) else None}
    except ValueError as exc:
        status = 503 if str(exc) in {"configured_scope_budget_exceeded", "unknown_tag_id"} else 400
        return JSONResponse(status_code=status, content={"available": False, "reason_code": str(exc)})
    except Exception:
        return JSONResponse(status_code=503, content={"available": False, "reason_code": "analysis_store_unavailable"})
