"""/api/v1/realtime/* 端点 — 实时行情 / 条件选股 / 贵金属。

设计要点：
* 上游 IO（腾讯 qt / 海通 mall / 黄金价格网）都是阻塞同步调用，必须丢到独立
  线程池。FastAPI 默认 threadpool（40 workers）跟 SQLite 查询共用，1Hz 轮询
  会把它打满，连累 db 查询排队。这里给 realtime 单独一池——被打满也只阻塞
  realtime 自己。
* 每路上游可能不可用（依赖第三方网站结构）。三个 fetch_realtime_* 用 try/
  except None fallback，运行时为 None 时端点返回 503。
"""

from __future__ import annotations

import asyncio as _asyncio
import os
from concurrent.futures import ThreadPoolExecutor as _TPE

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from _error_utils import safe_error

# ─── 独立线程池：仅服务于 /api/v1/realtime/* ─────────────────
_REALTIME_POOL = _TPE(max_workers=8, thread_name_prefix="realtime")
_REALTIME_TIMEOUT = float(os.getenv("FIN_DATA_REALTIME_TIMEOUT", "10"))


async def _run_realtime(fn, *args, **kwargs):
    """把同步上游调用 schedule 到独立池 + 强制超时上限。"""
    loop = _asyncio.get_event_loop()
    fut = loop.run_in_executor(_REALTIME_POOL, lambda: fn(*args, **kwargs))
    return await _asyncio.wait_for(fut, timeout=_REALTIME_TIMEOUT)


# ─── 上游 fetcher：可选 import，缺失时端点返回 503 ───────────
try:
    from realtime_quotes import fetch_realtime_quotes
except Exception:
    fetch_realtime_quotes = None  # type: ignore[assignment]

try:
    from realtime_conditions import fetch_realtime_conditions
except Exception:
    fetch_realtime_conditions = None  # type: ignore[assignment]

try:
    from realtime_precious_metals import fetch_realtime_precious_metals
except Exception:
    fetch_realtime_precious_metals = None  # type: ignore[assignment]


router = APIRouter(prefix="/api/v1/realtime", tags=["realtime"])


@router.get("/quotes")
async def api_realtime_quotes(
    symbols: str | None = Query(
        None,
        description="逗号分隔的 sh/sz 代码列表，例如 sh000001,sz399001,sh600570。"
        " 为空时默认使用一组大盘指数。",
    )
):
    """实时行情：腾讯 qt.gtimg.cn。上游 IO 走独立 _REALTIME_POOL。"""
    if fetch_realtime_quotes is None:
        return JSONResponse(status_code=503, content={"error": "realtime_quotes_unavailable"})
    symbols_list = []
    if symbols:
        symbols_list = [s.strip() for s in symbols.split(",") if s.strip()]
    try:
        return await _run_realtime(fetch_realtime_quotes, symbols_list)
    except _asyncio.TimeoutError:
        return JSONResponse(status_code=504, content={"error": "realtime_upstream_timeout"})
    except Exception as e:  # noqa: B902
        return safe_error("realtime_upstream_error", e, status=502)


@router.get("/conditions")
async def api_realtime_conditions(
    strategy: str | None = Query(
        None,
        description="预设策略 ID（如 box_breakout/laoya_head 等），优先于 q 使用。",
    ),
    q: str | None = Query(
        None,
        description="自由文本条件，当 strategy 未提供或未匹配成功时使用。",
    ),
    limit: int = Query(200, ge=1, le=500),
    add_index: int = Query(1, ge=0, le=1),
):
    """实时条件选股：海通 mall.95579.com。上游 IO 走独立 _REALTIME_POOL。"""
    if fetch_realtime_conditions is None:
        return JSONResponse(status_code=503, content={"error": "realtime_conditions_unavailable"})
    try:
        return await _run_realtime(
            fetch_realtime_conditions,
            strategy=strategy, q=q, limit=limit, add_index=add_index,
        )
    except _asyncio.TimeoutError:
        return JSONResponse(status_code=504, content={"error": "realtime_upstream_timeout"})
    except ValueError as ve:
        # ValueError 大都来自参数校验失败（query_is_empty / bad strategy 等）—
        # 这是用户可纠正的错误，给短消息保留可用性，不走 trace_id。
        msg = str(ve)
        if msg == "query_is_empty":
            return JSONResponse(status_code=400, content={
                "error": "query_is_empty", "message": "strategy 与 q 不能同时为空",
            })
        return JSONResponse(status_code=400, content={
            "error": "bad_request", "message": msg[:200],
        })
    except Exception as e:  # noqa: B902
        return safe_error("realtime_conditions_upstream_error", e, status=502)


@router.get("/precious-metals")
async def api_realtime_precious_metals(
    products: str
    | None = Query(
        None,
        description="逗号分隔的产品键，如 hf_XAU,hf_XAG,gds_AUTD。为空时返回默认 6 种（伦敦金/银、铂金、钯金、黄金T+D、白银T+D）。",
    ),
):
    """贵金属实时价格：黄金价格网。上游 IO 走独立 _REALTIME_POOL。"""
    if fetch_realtime_precious_metals is None:
        return JSONResponse(status_code=503, content={"error": "realtime_precious_metals_unavailable"})
    product_keys = None
    if products:
        product_keys = [k.strip() for k in products.split(",") if k.strip()]
    try:
        return await _run_realtime(fetch_realtime_precious_metals, product_keys=product_keys)
    except _asyncio.TimeoutError:
        return JSONResponse(status_code=504, content={"error": "realtime_upstream_timeout"})
    except Exception as e:  # noqa: B902
        return safe_error("realtime_precious_metals_upstream_error", e, status=502)
