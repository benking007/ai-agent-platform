"""Credential-free upstream transport. Redirects, cookies and arbitrary URLs are forbidden."""
from __future__ import annotations

from dataclasses import dataclass
import json
import threading
import time

import httpx

from .parsers import SourceError
from .registry import DATASETS

_LOCK = threading.Lock()
_NEXT_REQUEST = 0.0
_ALLOWED = {"a", "c", "PhoneOSNew", "VerSion", "apiv", "PlateID", "StockID", "Date", "Time", "Type", "Order", "st", "Index", "IsZZ", "TSZB", "TSZB_Type"}
_STOCK_DIRECT_PARAMS = {"a", "c", "PhoneOSNew", "VerSion", "apiv", "StockID"}
MAX_BODY = 4 * 1024 * 1024


@dataclass
class Response:
    body: bytes
    http_status: int
    fetched_at: float
    latency_ms: int

    def payload(self):
        if self.http_status in {401, 403}:
            raise SourceError("auth_required", "上游拒绝匿名访问", restricted=True)
        if self.http_status == 429:
            raise SourceError("rate_limited", "上游限流，等待后续采集")
        if self.http_status != 200:
            raise SourceError("upstream_http_error", f"上游 HTTP {self.http_status}")
        try:
            return json.loads(self.body)
        except (ValueError, UnicodeError):
            raise SourceError("invalid_json", "上游返回非 JSON 内容") from None


class Client:
    def __init__(self, *, transport=None, pace: float = 1.0, max_requests: int | None = None):
        if max_requests is not None and (type(max_requests) is not int or not 1 <= max_requests <= 1000):
            raise ValueError("invalid_request_budget")
        self.transport, self.pace = transport, max(0, pace)
        self.max_requests, self.requests = max_requests, 0

    def fetch(self, dataset: str, params: dict) -> Response:
        global _NEXT_REQUEST
        spec = DATASETS[dataset]
        if set(params) - _ALLOWED or params.get("a") != spec.action or params.get("c") != spec.controller:
            raise ValueError("unreviewed_upstream_request")
        if dataset in {"stock_profile", "stock_plates"} and set(params) - (_STOCK_DIRECT_PARAMS | ({"Type"} if dataset == "stock_plates" else set())):
            raise ValueError("unreviewed_upstream_request")
        with _LOCK:
            if self.max_requests is not None and self.requests >= self.max_requests:
                raise SourceError("request_budget_exceeded", "达到本次采集请求预算，保留已有快照")
            self.requests += 1
            delay = max(0, _NEXT_REQUEST - time.monotonic()) if self.pace else 0
            if delay:
                time.sleep(delay)
            _NEXT_REQUEST = time.monotonic() + self.pace
        started = time.monotonic()
        try:
            # A fresh client per request never reuses a server cookie or environment credentials.
            with httpx.Client(timeout=12, follow_redirects=False, trust_env=False, transport=self.transport,
                              headers={"User-Agent": "Dalvik/2.1.0 (Linux; U; Android 14; V2178A Build/UP1A.231005.007)"}) as client:
                with client.stream(spec.method, f"https://{spec.host}/w1/api/index.php",
                                   params=params if spec.method == "GET" else None,
                                   data=params if spec.method == "POST" else None) as response:
                    chunks, size = [], 0
                    for chunk in response.iter_bytes():
                        size += len(chunk)
                        if size > MAX_BODY:
                            raise SourceError("response_too_large", "上游响应超过采集上限")
                        chunks.append(chunk)
                    return Response(b"".join(chunks), response.status_code, time.time(), round((time.monotonic() - started) * 1000))
        except httpx.HTTPError:
            raise SourceError("network_error", "上游网络连接、超时或 TLS 校验失败") from None
