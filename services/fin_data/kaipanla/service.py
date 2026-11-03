"""Bounded collection and cache-only business reads."""
from __future__ import annotations

from datetime import datetime, timedelta
import os
import time
from zoneinfo import ZoneInfo

from .client import Client
from .parsers import SourceError, parse
from .registry import DATASETS, RANKED_DATASETS, TAG_NAMES, UNDATED_DATASETS, request_params, tag_scope, validate_date, validate_scope
from .store import Store, query_key

TZ = ZoneInfo("Asia/Shanghai")


def enabled():
    return os.getenv("KAIPANLA_ENABLED", "1").lower() not in {"0", "false", "off"}


def configured_scopes():
    plates = list(dict.fromkeys(item.strip() for item in os.getenv("KAIPANLA_PLATES", "801159").split(",") if item.strip()))
    symbols = list(dict.fromkeys(item.strip() for item in os.getenv("KAIPANLA_AUCTION_SYMBOLS", "000785").split(",") if item.strip()))
    if len(plates) > 10 or len(symbols) > 30:
        raise ValueError("configured_scope_budget_exceeded")
    scopes = [(dataset, plate.strip()) for dataset in ("tags", "members", "institution_ranking") for plate in plates if plate.strip()]
    tag_ids = list(dict.fromkeys(item.strip() for item in os.getenv("KAIPANLA_TAG_IDS", "7,8,13,16,19,21,66,69").split(",") if item.strip()))
    if any(tag_id not in TAG_NAMES for tag_id in tag_ids):
        raise ValueError("unknown_tag_id")
    scopes += [("tag_stocks", tag_scope(plate.strip(), tag_id)) for plate in plates if plate.strip() for tag_id in tag_ids]
    scopes += [("auction", symbol.strip()) for symbol in symbols if symbol.strip()] + [("dragon_tiger", "market")]
    for dataset, scope in scopes:
        validate_scope(dataset, scope)
    return scopes


def calendar_date(store, *, now=None, deadline_hour=16):
    now = now or datetime.now(TZ)
    local = now.astimezone(TZ)
    cutoff = local.date() - timedelta(days=int(local.hour < deadline_hour))
    conn = store.connect()
    try:
        row = conn.execute("SELECT MAX(trade_date) AS d FROM core_trade_calendar WHERE market IN ('SH','SZ','BJ') AND is_trade_day=1 AND trade_date<=?", (cutoff.isoformat(),)).fetchone()
        value = str(row["d"])[:10] if row and row["d"] else None
        return validate_date(value)
    except Exception:
        return None
    finally:
        conn.close()


class Service:
    def __init__(self, store=None, client=None):
        self.store, self.client = store or Store(), client or Client()

    def refresh(self, dataset, scope, requested_date=None, *, max_pages=50):
        validate_scope(dataset, scope)
        validate_date(requested_date)
        if dataset == "stock_plates":
            requested_date = None
        if dataset not in UNDATED_DATASETS and requested_date is None:
            raise ValueError("date_required")
        if type(max_pages) is not int or not 1 <= max_pages <= 50:
            raise ValueError("invalid_page_budget")
        key = query_key(dataset, scope, requested_date)
        evidence, latency = [], 0
        try:
            if not enabled():
                raise SourceError("source_disabled", "采集开关已关闭", restricted=True)
            tag = None
            if dataset in RANKED_DATASETS:
                plate = scope.split(":")[0]
                cached = self.store.snapshot("tags", plate)
                if not cached or time.time() - cached["fetched_at"] > DATASETS["tags"].ttl:
                    refreshed = self.refresh("tags", plate)
                    if not refreshed["available"]:
                        raise SourceError("tag_config_unavailable", "板块标签配置暂不可用")
                    cached = self.store.snapshot("tags", plate)
                wanted = scope.split(":")[1] if dataset == "tag_stocks" else "20" if dataset == "institution_ranking" else "3"
                tag = next((row["raw"] for row in cached["payload"]["items"] if row["tag_id"] == wanted), None)
                if tag is None or str(tag.get("IsOpen")) != "1":
                    raise SourceError("tag_restricted", "该板块的目标标签当前未开放", restricted=True)
            all_rows, symbols, total, page_hashes = [], set(), None, set()
            result, pagination_issue, field_schema, upstream_labels = None, None, None, None
            pages = max_pages if dataset in RANKED_DATASETS else 1
            for page in range(pages):
                # Some small ranking pools change scope on Index>0. Re-read the
                # advertised small pool at Index=0, then require the exact Count.
                single_response = page == 1 and total is not None and 30 < total <= 100
                try:
                    params = request_params(dataset, scope, requested_date, index=0 if single_response else page * 30,
                                            page_size=total if single_response else 30, tag=tag)
                except ValueError:
                    raise SourceError("schema_changed", "上游标签排序参数变化，等待核验") from None
                for attempt in range(2):
                    response = None
                    try:
                        response = self.client.fetch(dataset, params)
                        latency += response.latency_ms
                        evidence.append(self.store.evidence(dataset, key, params, response))
                        payload = response.payload()
                        break
                    except SourceError as exc:
                        retryable = exc.code in {"network_error", "rate_limited"} or (response is not None and 500 <= response.http_status < 600)
                        if attempt or not retryable:
                            raise
                        time.sleep(1)
                result = parse(dataset, payload, requested_date, tag_id=wanted if tag else None)
                if dataset in {"auction", "stock_profile"} and str(payload.get("code")) != scope:
                    raise SourceError("scope_mismatch", "响应股票代码与请求不符")
                if dataset == "stock_plates":
                    # Upstream returns neither stock code nor date. Bind the
                    # observations to the reviewed request/evidence, without
                    # claiming a response-verified identity or historical day.
                    result.update(requested_symbol=scope, scope_binding="request_evidence",
                                  observed_at=datetime.fromtimestamp(response.fetched_at, TZ).isoformat())
                    for row in result["items"]:
                        row.update(symbol=scope, symbol_source="request_evidence")
                elif dataset == "stock_profile":
                    result.update(scope_binding="response_code", observed_at=datetime.fromtimestamp(response.fetched_at, TZ).isoformat())
                if dataset not in RANKED_DATASETS:
                    all_rows = result["items"]
                    break
                if field_schema is not None and (result.get("field_schema") != field_schema or result.get("upstream_labels") != upstream_labels):
                    raise SourceError("tag_schema_changed", "分页时标签表头或报告期发生变化，未拼接数据")
                field_schema, upstream_labels = result.get("field_schema"), result.get("upstream_labels")
                if total is not None and result["upstream_total"] != total:
                    pagination_issue = "upstream_total_changed"
                    break
                if single_response:
                    if len(result["items"]) != total:
                        pagination_issue = "pagination_inconsistent"
                        break
                    all_rows, symbols, page_hashes = [], set(), set()
                total = result["upstream_total"]
                page_symbols = [row["symbol"] for row in result["items"]]
                if len(page_symbols) != len(set(page_symbols)):
                    raise SourceError("duplicate_symbols", "单页股票代码重复，未更新快照")
                signature = tuple(page_symbols)
                if signature in page_hashes or any(symbol in symbols for symbol in page_symbols):
                    pagination_issue = "pagination_overlap"
                    break
                page_hashes.add(signature)
                symbols.update(page_symbols)
                all_rows.extend(result["items"])
                if len(all_rows) == total:
                    break
                if len(all_rows) > total or len(result["items"]) != 30:
                    pagination_issue = "pagination_inconsistent"
                    break
            complete = len(all_rows) == total if total is not None else None
            if dataset in RANKED_DATASETS and not complete:
                pagination_issue = pagination_issue or "page_budget_exceeded"
            result.update(items=all_rows, row_count=len(all_rows), upstream_total=total if total is not None else result["upstream_total"],
                          is_complete=complete if dataset in RANKED_DATASETS else None,
                          dataset=dataset, scope=scope, requested_date=requested_date,
                          coverage_basis="upstream_query_count" if total is not None else "response_sample",
                          universe_complete=None, evidence_ids=evidence, source="kaipanla", parser_version=2,
                          selected_tag=tag,
                          query_mode="tag_pool_base_order" if dataset == "tag_stocks" else "ranking" if dataset in RANKED_DATASETS else "response",
                          ordering={"Type": params.get("Type"), "Order": params.get("Order"), "IsZZ": params.get("IsZZ"), "TSZB": params.get("TSZB"), "TSZB_Type": params.get("TSZB_Type")},
                          field_mapping="upstream_named_keys" if dataset == "stock_profile" else "verified_plate_prefix" if dataset == "stock_plates" else "header_aligned_extensions" if result.get("field_schema") else "verified_prefix_only" if dataset in RANKED_DATASETS else "verified_fields")
            state = "partial" if pagination_issue else "healthy"
            details = {"row_count": len(all_rows), "upstream_total": result["upstream_total"], "is_complete": result["is_complete"], "data_date": result["data_date"], "evidence_ids": evidence, "latency_ms": latency,
                       "semantic_status": result.get("semantic_status"), "semantic_warnings": result.get("semantic_warnings", [])}
            self.store.record(dataset, scope, requested_date, state=state, reason_code=pagination_issue, payload=result, details=details)
            return {"available": True, "status": state, "reason_code": pagination_issue, **result}
        except SourceError as exc:
            state = "disabled" if exc.code == "source_disabled" else "restricted" if exc.restricted else "failed"
            self.store.record(dataset, scope, requested_date, state=state, reason_code=exc.code, reason=str(exc), details={"evidence_ids": evidence, "latency_ms": latency})
            return {"available": False, "status": state, "reason_code": exc.code, "message": str(exc), "dataset": dataset, "scope": scope}

    def read(self, dataset, scope, requested_date=None):
        validate_scope(dataset, scope)
        validate_date(requested_date)
        if dataset == "stock_plates":
            requested_date = None
        cached = self.store.snapshot(dataset, scope, requested_date)
        state = self.store.status(dataset, scope, requested_date)
        if not cached:
            return {"available": False, "status": state["result_state"] if state else "not_collected",
                    "reason_code": state["reason_code"] if state else None,
                    "message": state["reason"] if state else None,
                    "dataset": dataset, "scope": scope, "requested_date": requested_date, "items": []}
        stale = time.time() - cached["fetched_at"] > DATASETS[dataset].ttl
        return {"available": True, **cached["payload"], "fetched_at": datetime.fromtimestamp(cached["fetched_at"], TZ).isoformat(),
                "stale": stale, "last_attempt_status": state["result_state"] if state else None,
                "last_error_code": state["reason_code"] if state else None}


_SERVICE = None


def get_service():
    global _SERVICE
    if _SERVICE is None:
        _SERVICE = Service()
    return _SERVICE
