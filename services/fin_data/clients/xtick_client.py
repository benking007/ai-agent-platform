#!/usr/bin/env python3
"""退役 XTick 第三方读穿兼容客户端。

采集已于 2026-09-04 停用；本客户端仅供保留的兼容路由单次读穿，
不应被新的消费方、采集任务或兜底链路引用。

- 自动解压 zip（内含 data.json）/ gzip / 纯 JSON
- Token、请求间隔与可配置重试；兼容路由固定单次请求，避免权限错误重试风暴
- 历史类接口在盘中窗口（09:00-11:30、13:00-15:00 北京时间）拒绝调用
"""

from __future__ import annotations

import gzip
import io
import json
import logging
import os
import re
import time
import zipfile
from datetime import datetime, timedelta, timezone
from datetime import time as dtime
from typing import Any
from urllib.parse import urljoin

import requests

logger = logging.getLogger("xtick_client")

BEIJING_TZ = timezone(timedelta(hours=8))

_HISTORY_AM_START = dtime(9, 0)
_HISTORY_AM_END = dtime(11, 30)
_HISTORY_PM_START = dtime(13, 0)
_HISTORY_PM_END = dtime(15, 0)


class XTickError(RuntimeError):
    """XTick 客户端错误基类。"""


class XTickHistoryWindowError(XTickError):
    """历史接口处于盘中禁调窗口。"""


class XTickRequestError(XTickError):
    """请求失败（含重试耗尽）。"""


def is_history_window_blocked(now: datetime | None = None) -> bool:
    """历史类接口在 09:00-11:30、13:00-15:00（北京）禁调。"""
    if now is None:
        now = datetime.now(BEIJING_TZ)
    elif now.tzinfo is None:
        now = now.replace(tzinfo=BEIJING_TZ)
    else:
        now = now.astimezone(BEIJING_TZ)
    t = now.time()
    morning = _HISTORY_AM_START <= t <= _HISTORY_AM_END
    afternoon = _HISTORY_PM_START <= t <= _HISTORY_PM_END
    return morning or afternoon


_TOKEN_RE = re.compile(r"token=[0-9a-fA-F]+", re.IGNORECASE)


def redact_token(msg: Any) -> str:
    return _TOKEN_RE.sub("token=***", str(msg))


def _is_rate_limited(payload: Any) -> bool:
    if not isinstance(payload, dict):
        return False
    msg = str(payload.get("message") or "")
    return "没有该接口请求权限" in msg or "限流" in msg or "过于频繁" in msg


def history_window_message(now: datetime | None = None) -> str:
    stamp = (now or datetime.now(BEIJING_TZ)).strftime("%Y-%m-%d %H:%M:%S")
    return (
        f"XTick 历史接口盘中禁调（09:00-11:30 / 13:00-15:00 北京时间），"
        f"当前 {stamp}，请午休或约 15:30 后再试"
    )


def _decode_payload(content: bytes) -> Any:
    """按魔数区分 zip / gzip / 纯 JSON。"""
    if not content:
        raise XTickRequestError("XTick 响应为空")

    raw = content
    if raw[:2] == b"\x1f\x8b":
        raw = gzip.decompress(raw)
    if raw[:2] == b"PK":
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            names = zf.namelist()
            if not names:
                raise XTickRequestError("XTick zip 包为空")
            name = "data.json" if "data.json" in names else names[0]
            raw = zf.read(name)
        if raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)

    text = raw.decode("utf-8-sig", errors="replace").strip()
    if not text:
        raise XTickRequestError("XTick 解压后正文为空")
    try:
        return json.loads(text)
    except json.JSONDecodeError as exc:
        preview = text[:200].replace("\n", " ")
        raise XTickRequestError(f"XTick JSON 解析失败: {exc}; preview={preview}") from exc


class XTickClient:
    def __init__(
        self,
        token: str | None = None,
        base_url: str | None = None,
        request_interval: float = 0.35,
        timeout: float = 60.0,
        max_retries: int = 3,
    ) -> None:
        self.token = (token or os.environ.get("XTICK_TOKEN") or "").strip()
        self.base_url = (base_url or os.environ.get("XTICK_BASE_URL") or "http://api.xtick.top").rstrip("/")
        self.request_interval = max(0.0, float(request_interval))
        self.timeout = timeout
        self.max_retries = max(1, int(max_retries))
        self._last_call_at = 0.0
        self._session: requests.Session | None = None

    def _get_session(self) -> requests.Session:
        """Create the HTTP session only when a live compatibility call is made."""
        if self._session is None:
            self._session = requests.Session()
            self._session.headers.update(
                {
                    "User-Agent": "fin-data-xtick/1.0",
                    "Accept": "*/*",
                }
            )
        return self._session

    def _throttle(self, interval: float | None = None) -> None:
        gap = self.request_interval if interval is None else interval
        if gap <= 0:
            return
        wait = gap - (time.time() - self._last_call_at)
        if wait > 0:
            time.sleep(wait)

    def get_json(
        self,
        path: str,
        params: dict[str, Any] | None = None,
        *,
        history: bool = False,
        request_interval: float | None = None,
    ) -> Any:
        """GET 并自动处理 zip / gzip / JSON。history=True 时校验盘中窗口。"""
        if not self.token:
            raise XTickRequestError("XTICK_TOKEN 未配置；XTick 实时兼容读穿不可用")
        if history and is_history_window_blocked():
            raise XTickHistoryWindowError(history_window_message())

        url = path if path.startswith(("http://", "https://")) else urljoin(self.base_url + "/", path.lstrip("/"))
        merged: dict[str, Any] = dict(params or {})
        merged["token"] = self.token

        last_err: Exception | None = None
        for attempt in range(1, self.max_retries + 1):
            self._throttle(request_interval)
            self._last_call_at = time.time()
            try:
                resp = self._get_session().get(url, params=merged, timeout=self.timeout)
                if resp.status_code >= 400:
                    raise XTickRequestError(
                        f"HTTP {resp.status_code} {url}: {redact_token(resp.text[:200])}"
                    )
                payload = _decode_payload(resp.content)
                if _is_rate_limited(payload):
                    raise XTickRequestError(redact_token(payload.get("message") or "rate limited"))
                return payload
            except XTickHistoryWindowError:
                raise
            except Exception as exc:  # noqa: BLE001 — 重试网络/解析错误
                last_err = exc
                logger.warning(
                    "XTick 请求失败 attempt=%s/%s %s: %s",
                    attempt,
                    self.max_retries,
                    url,
                    redact_token(exc),
                )
                if attempt < self.max_retries:
                    msg = str(exc)
                    delay = 90.0 * attempt if ("没有该接口请求权限" in msg or "限流" in msg) else 1.5 * attempt
                    logger.info("XTick 退避 %.0fs 后重试", delay)
                    time.sleep(delay)
        raise XTickRequestError(f"XTick 请求重试耗尽: {url}: {redact_token(last_err)}") from last_err


def extract_rows(payload: Any) -> list[dict[str, Any]]:
    """把 XTick 各种包一层的返回摊成 list[dict]。单对象（情绪）包成一行。"""
    if payload is None:
        return []
    if isinstance(payload, list):
        return [x for x in payload if isinstance(x, dict)]
    if not isinstance(payload, dict):
        return []
    if payload.get("data") is None and payload.get("message"):
        logger.warning("XTick 业务错误: %s", redact_token(payload.get("message")))
        return []
    for key in ("data", "list", "result", "items", "rows"):
        val = payload.get(key)
        if isinstance(val, list):
            return [x for x in val if isinstance(x, dict)]
        if isinstance(val, dict):
            nested = extract_rows(val)
            if nested:
                return nested
    return [payload]
