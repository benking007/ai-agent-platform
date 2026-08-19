"""ASPD east-money client — 防封统一入口。

ASPD = a-stock-direct: 不走 Tushare、直接打公开 HTTP 数据源的子模块。
本模块只解决一个问题：东财系（push2 / datacenter / reportapi / search /
np-weblist 等）有 IP 限流（≥5/s 或 ≥10 并发 或 ≥200/分钟 → 临时封 IP）。

把 a-stock-data SKILL.md 的 `em_get()` 节流逻辑移到 fin-data 进程内：
  - 串行限流（最小间隔 EM_MIN_INTERVAL + 0.1~0.5s 随机抖动）
  - 复用 Keep-Alive session（一个进程一套连接）
  - 默认 UA + 30s timeout
  - 节流是进程级的（threading.Lock 保护），多请求并发也会排队

任何调东财接口的 fin-data 模块都应通过 `em_get()` —— 不要直接 requests.get。
"""

from __future__ import annotations

import os
import random
import threading
import time
from typing import Any

import requests

from clients.aspd_health import record_fail, record_ok

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)


def _source_tag(url: str) -> str:
    """从 URL 推一个 source name，方便健康面板分组。"""
    if "reportapi" in url:
        return "eastmoney.reportapi"
    if "pdf.dfcfw" in url:
        return "eastmoney.pdf"
    if "np-weblist" in url or "np.eastmoney" in url:
        return "eastmoney.news"
    if "push2his" in url:
        return "eastmoney.push2his"
    if "push2" in url:
        return "eastmoney.push2"
    return "eastmoney.other"


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        v = float(raw)
    except ValueError:
        return default
    return v if v > 0 else default


# 两次东财请求最小间隔（秒）。批量筛选场景建议调大到 1.5~2。
# Override via ASPD_EM_MIN_INTERVAL=1.5
EM_MIN_INTERVAL = _env_float("ASPD_EM_MIN_INTERVAL", 1.0)

# 默认 HTTP 超时（秒）。Override via ASPD_EM_TIMEOUT=20
EM_TIMEOUT = _env_float("ASPD_EM_TIMEOUT", 15.0)

_SESSION = requests.Session()
_SESSION.headers.update({"User-Agent": UA})

_lock = threading.Lock()
_last_call_at: float = 0.0


class EmHttpError(RuntimeError):
    """东财请求失败 — HTTP 非 2xx 或 JSON 不可解析。
    路由层应 catch + 返回 503，不要返回 500：东财失效是 monthly 事件，
    不是 fin-data 服务自身的崩溃。"""

    def __init__(self, msg: str, *, status_code: int | None = None, url: str | None = None):
        super().__init__(msg)
        self.status_code = status_code
        self.url = url


def em_get(
    url: str,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float | None = None,
    **kwargs: Any,
) -> requests.Response:
    """东财统一请求入口：节流 + session 复用 + 默认 UA。

    所有 eastmoney.com 接口都应通过它请求，避免高频被封 IP。

    socket / DNS / 超时 等网络层异常 → 抛 EmHttpError(status_code=None)，
    让 caller 用一种异常处理上游所有失败（5xx + 风控断连 + 超时）。
    HTTP 状态码本身不在这层判断——返回原始 Response 让 caller 决定。
    （某些端点 200 但 body.code 是 10003，这种业务错由 caller 解释）
    """
    global _last_call_at
    # 节流：进程级锁内决定睡多久，避免并发竞争
    with _lock:
        wait = EM_MIN_INTERVAL - (time.time() - _last_call_at)
        if wait > 0:
            time.sleep(wait + random.uniform(0.1, 0.5))
        _last_call_at = time.time()

    try:
        return _SESSION.get(
            url,
            params=params,
            headers=headers,
            timeout=timeout if timeout is not None else EM_TIMEOUT,
            **kwargs,
        )
    except requests.exceptions.RequestException as e:
        # 大陆住宅 IP 偶发 RemoteDisconnected / ConnectionRefused，
        # 也归一为 EmHttpError 让路由层降级 503，避免冒泡成 500。
        raise EmHttpError(
            f"eastmoney network error: {type(e).__name__}: {e}",
            status_code=None,
            url=url,
        ) from e


def em_get_json(
    url: str,
    params: dict[str, Any] | None = None,
    headers: dict[str, str] | None = None,
    timeout: float | None = None,
) -> Any:
    """em_get + 强制 JSON 解析。HTTP 非 2xx 或 body 非 JSON → EmHttpError。
    成功 / 失败都汇报到 aspd_health 健康面板。"""
    source = _source_tag(url)
    t0 = time.time()
    try:
        r = em_get(url, params=params, headers=headers, timeout=timeout)
    except EmHttpError as e:
        record_fail(source, error=str(e), status_code=e.status_code, upstream_url=url)
        raise
    if not (200 <= r.status_code < 300):
        msg = f"eastmoney HTTP {r.status_code}: {r.text[:200]}"
        record_fail(source, error=msg, status_code=r.status_code, upstream_url=url)
        raise EmHttpError(msg, status_code=r.status_code, url=url)
    try:
        data = r.json()
    except ValueError as e:
        msg = f"eastmoney returned non-JSON body: {e}; head={r.text[:200]}"
        record_fail(source, error=msg, status_code=r.status_code, upstream_url=url)
        raise EmHttpError(msg, status_code=r.status_code, url=url) from e
    record_ok(source, extra={"latency_ms": round((time.time() - t0) * 1000, 1)})
    return data
