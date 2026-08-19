"""进程级 LRU + TTL cache helper（轻量、无依赖）。

适用于 fin-data 中"几乎不变"的参考数据接口（fund_manager / etf_basic /
fund_portfolio 等），相比 data_mirror 的持久化镜像，本工具：

  - 进程级内存，重启即失效
  - LRU 容量上限避免 OOM
  - TTL 通过把当前小时号注入 cache key 实现：同一参数 N 小时内 0 上游
  - 装饰器风格，路由 / 业务函数加一行即可生效

用法：
    @ttl_lru_cache(ttl_seconds=3600, maxsize=2000)
    def some_route(ts_code, ...):
        return fetch_from_upstream(ts_code, ...)

设计哲学：dossier 调用这些接口时不需要精确的"刚刚更新"，1 小时延迟完全
可以接受（基金经理、ETF 元信息季度才动一次）。
"""

from __future__ import annotations

import functools
import time
from typing import Any, Callable


def ttl_lru_cache(ttl_seconds: int = 3600, maxsize: int = 2000):
    """LRU cache with time-bucketed TTL.

    实现要点：用 floor(time / ttl_seconds) 作为额外 key 元素，新桶自动让
    旧条目"失效"（实际仍占 LRU 一槽位，但 maxsize 上限够大就行）。
    """
    def decorator(fn: Callable[..., Any]) -> Callable[..., Any]:
        cached = functools.lru_cache(maxsize=maxsize)(_inject_bucket(fn))

        @functools.wraps(fn)
        def wrapper(*args, **kwargs):
            bucket = int(time.time() // ttl_seconds)
            # 把 bucket 作为最后一个 kwarg 注入，让 lru_cache 把它纳入 key
            return cached(*args, _ttl_bucket=bucket, **kwargs)

        wrapper.cache_clear = cached.cache_clear  # type: ignore[attr-defined]
        wrapper.cache_info = cached.cache_info    # type: ignore[attr-defined]
        return wrapper

    return decorator


def _inject_bucket(fn: Callable[..., Any]) -> Callable[..., Any]:
    """让 fn 接收 _ttl_bucket kwarg 但不使用（仅作为 LRU key 元素）。"""
    @functools.wraps(fn)
    def inner(*args, _ttl_bucket=0, **kwargs):
        return fn(*args, **kwargs)
    return inner
