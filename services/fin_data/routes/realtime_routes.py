"""/api/v1/realtime/* 端点 — 实时行情 / 条件选股 / 贵金属。

设计要点：
* 上游 IO（实时行情 / 条件选股 / 贵金属）都是阻塞同步调用，必须丢到独立
  线程池。FastAPI 默认 threadpool（40 workers）跟 SQLite 查询共用，1Hz 轮询
  会把它打满，连累 db 查询排队。这里给 realtime 单独一池——被打满也只阻塞
  realtime 自己。conditions 另用有在途限额的专用池，避免慢海通请求占满行情池。
* 每路上游可能不可用（依赖第三方网站结构）。三个 fetch_realtime_* 用 try/
  except None fallback，运行时为 None 时端点返回 503。
"""

from __future__ import annotations

import asyncio as _asyncio
import os
from concurrent.futures import ThreadPoolExecutor as _TPE
from threading import BoundedSemaphore
from time import monotonic

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from app.error_contract import value_error_response
from core._error_utils import safe_error
from routes.param_desc import DESC_LIMIT

# ─── 独立线程池：仅服务于 /api/v1/realtime/* ─────────────────
_REALTIME_POOL = _TPE(max_workers=8, thread_name_prefix="realtime")
# Conditions 的同步 HTTP 单独隔离；零等待队列，防止超时后积压工作。
_CONDITIONS_WORKERS = 4
_CONDITIONS_POOL = _TPE(
    max_workers=_CONDITIONS_WORKERS, thread_name_prefix="conditions"
)
_CONDITIONS_SLOTS = BoundedSemaphore(_CONDITIONS_WORKERS)
_REALTIME_TIMEOUT = float(os.getenv("FIN_DATA_REALTIME_TIMEOUT", "10"))
_REALTIME_TIMEOUTS: dict[str, float] = {
    "market-breadth": 45.0,
    "market-flow": 45.0,
}

def _timeout_for(name: str | None) -> float:
    if name and name in _REALTIME_TIMEOUTS:
        return float(_REALTIME_TIMEOUTS[name])
    return float(_REALTIME_TIMEOUT)

async def _run_realtime(
    fn, *args, name: str | None = None, timeout: float | None = None, **kwargs
):
    """把同步上游调用 schedule 到独立池 + 按端点名取超时。"""
    loop = _asyncio.get_running_loop()
    limit = float(timeout) if timeout is not None else _timeout_for(name)
    if name == "conditions":
        started = monotonic()
        slots = _CONDITIONS_SLOTS
        if not slots.acquire(blocking=False):
            return JSONResponse(
                status_code=503,
                content={
                    "error": "realtime_conditions_busy",
                    "error_code": "queue_full",
                    "retryable": True,
                    "message": "条件选股在途请求已满，请稍后重试",
                },
            )
        # 同一单调时钟 deadline；给响应解析/返回预留 20%，上游另有 8s 上限。
        kwargs["deadline"] = started + limit * 0.8
        try:
            worker = _CONDITIONS_POOL.submit(fn, *args, **kwargs)
        except BaseException:
            slots.release()
            raise
        # 只能在真实工作完成（或排队任务被成功取消）后释放，不能在 wait_for 超时释放。
        worker.add_done_callback(lambda _: slots.release())
        fut = _asyncio.wrap_future(worker, loop=loop)
        return await _asyncio.wait_for(
            fut, timeout=max(0, started + limit - monotonic())
        )
    fut = loop.run_in_executor(_REALTIME_POOL, lambda: fn(*args, **kwargs))
    return await _asyncio.wait_for(fut, timeout=limit)

# ─── 上游 fetcher：可选 import，缺失时端点返回 503 ───────────
try:
    from services.realtime_quotes import fetch_realtime_quotes
except Exception:
    fetch_realtime_quotes = None  # type: ignore[assignment]

try:
    from services.realtime_conditions import STRATEGY_QUERIES, fetch_realtime_conditions
except Exception:
    fetch_realtime_conditions = None  # type: ignore[assignment]
    STRATEGY_QUERIES = {}  # type: ignore[assignment]

try:
    from services.realtime_precious_metals import fetch_realtime_precious_metals
except Exception:
    fetch_realtime_precious_metals = None  # type: ignore[assignment]

try:
    from services.realtime_sge_em import fetch_realtime_sge, PRODUCT_MAP as _SGE_PRODUCT_MAP
except Exception:
    fetch_realtime_sge = None  # type: ignore[assignment]
    _SGE_PRODUCT_MAP = {}  # type: ignore[assignment]

try:
    from services.realtime_hsgt_em import fetch_hsgt_today, fetch_hsgt_history, fetch_hsgt_realtime_kamt
except Exception:
    fetch_hsgt_today = None  # type: ignore[assignment]
    fetch_hsgt_history = None  # type: ignore[assignment]
    fetch_hsgt_realtime_kamt = None  # type: ignore[assignment]

try:
    from services.realtime_market_breadth import fetch_market_breadth
except Exception:
    fetch_market_breadth = None  # type: ignore[assignment]

try:
    from services.realtime_market_flow import fetch_market_flow
except Exception:
    fetch_market_flow = None  # type: ignore[assignment]

router = APIRouter(prefix="/api/v1/realtime", tags=["realtime"])

@router.get("/quotes")
async def api_realtime_quotes(
    symbols: str | None = Query(
        None,
        description=(
            "逗号分隔的 sh/sz/hk 代码列表，例如 sh000001,sz399001,hk00700。"
            " symbols / codes 二选一即可，至少传一个以指定标的；"
            "两者都不传时默认使用一组大盘指数。"
        ),
    ),
    codes: str | None = Query(
        None,
        description=(
            "symbols 的向后兼容别名。"
            " symbols / codes 二选一即可，至少传一个以指定标的；"
            "若两者同时给则 symbols 优先；两者都不传时默认使用一组大盘指数。"
        ),
    ),
):
    """实时行情：腾讯 qt.gtimg.cn。上游 IO 走独立 _REALTIME_POOL。"""
    if fetch_realtime_quotes is None:
        return JSONResponse(status_code=503, content={"error": "realtime_quotes_unavailable"})
    effective = symbols if symbols else codes
    symbols_list = []
    if effective:
        symbols_list = [s.strip() for s in effective.split(",") if s.strip()]
    if len(symbols_list) > 100:
        return JSONResponse(
            status_code=400,
            content={"error": "too_many_symbols", "limit": 100},
        )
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
        description="预设策略 ID（如 box_breakout/laoya_head 等），优先于 q 使用；未知 strategy 返回 400，即使提供 q 也不回退。",
    ),
    q: str | None = Query(
        None,
        description="自由文本条件，当 strategy 未提供或为空时使用；未知 strategy 返回 400，不回退 q。",
    ),
    limit: int = Query(200, ge=1, le=500, description=DESC_LIMIT),
    add_index: int = Query(1, ge=0, le=1),
    debug: bool = Query(False, description="启用时返回 upstream_raw 原始上游载荷。"),
):
    """条件选股；专用 4 worker、零等待队列，满载返回可重试的 503。

    realtime 仅在 Asia/Shanghai 的 morning / afternoon 时段为 true；
    trading_session / session_note 按每次返回时刻计算，交易日按工作日近似。
    09:25–09:30 归 pre_open（集合竞价结束，等待开盘）。
    fetched_at 是抓取时间；上游未提供行情时间，data_time 为 null，无法确认陈旧度。
    source=realtime_market 是兼容的来源标识，实时性请以 realtime 为准。
    """
    if fetch_realtime_conditions is None:
        return JSONResponse(
            status_code=503, content={"error": "realtime_conditions_unavailable"}
        )
    try:
        return await _run_realtime(
            fetch_realtime_conditions,
            name="conditions",
            strategy=strategy,
            q=q,
            limit=limit,
            add_index=add_index,
            debug=debug,
        )
    except _asyncio.TimeoutError:
        return JSONResponse(
            status_code=504,
            content={
                "error": "realtime_upstream_timeout",
                "error_code": "upstream_timeout",
                "upstream_status": None,
                "retryable": True,
                "message": "条件选股请求总时限已到",
            },
        )
    except ValueError as ve:
        # ValueError 大都来自参数校验失败（query_is_empty / bad strategy 等）—
        # 这是用户可纠正的错误，给短消息保留可用性，不走 trace_id。
        msg = str(ve)
        if msg.startswith("unknown_strategy:"):
            strategy_name = msg[len("unknown_strategy:") :].strip()
            message = (
                f"未知策略 {strategy_name}；请改用 ?q=<自然语言条件>（会自动翻译为海通条件），"
                "或使用 fin-data 预设策略 key（见 services/fin_data/docs/htsc-conditions-nl-map.md 与 STRATEGY_QUERIES）"
            )
            return value_error_response(
                "unknown_strategy",
                message,
                supported=sorted(STRATEGY_QUERIES),
                got=strategy_name,
                hint="不带 strategy，改用 ?q=<自然语言条件>；或使用 STRATEGY_QUERIES 中的预设 key",
            )
        if msg == "query_is_empty":
            return JSONResponse(
                status_code=400,
                content={
                    "error": "query_is_empty",
                    "message": "strategy 与 q 不能同时为空",
                },
            )
        if msg.startswith("query_unsupported:"):
            # NL 翻译层判定: 海通无对应概念且无可改写方言,明确拒绝而非透传空结果
            return JSONResponse(
                status_code=400,
                content={
                    "error": "query_unsupported",
                    "message": msg[len("query_unsupported:") :].strip()[:200],
                },
            )
        return JSONResponse(
            status_code=400,
            content={
                "error": "bad_request",
                "message": msg[:200],
            },
        )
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
        if len(product_keys) > 20:
            return JSONResponse(
                status_code=400,
                content={"error": "too_many_products", "limit": 20},
            )
    try:
        return await _run_realtime(fetch_realtime_precious_metals, product_keys=product_keys)
    except _asyncio.TimeoutError:
        return JSONResponse(status_code=504, content={"error": "realtime_upstream_timeout"})
    except Exception as e:  # noqa: B902
        return safe_error("realtime_precious_metals_upstream_error", e, status=502)

@router.get("/sge")
async def api_realtime_sge(
    products: str
    | None = Query(
        None,
        description="逗号分隔的 SGE 现货合约 ts_code，如 AU9999,AU9995,iAu995,PT9995。"
        " 为空时返回默认 4 种。可选范围见 PRODUCT_MAP。",
    ),
):
    """上海黄金交易所现货合约实时报价：东方财富 push2，失败回退黄金价格网 jin.js。

    填补 sge_daily 只有收盘日线、precious-metals 端点没有 Au99.99 等现货合约的缺口。
    上游 IO 走独立 _REALTIME_POOL；进程级 15s TTL 缓存抑制故障期重试风暴。
    """
    if fetch_realtime_sge is None:
        return JSONResponse(status_code=503, content={"error": "realtime_sge_unavailable"})
    product_keys = None
    if products:
        product_keys = [k.strip() for k in products.split(",") if k.strip()]
        if len(product_keys) > 20:
            return JSONResponse(
                status_code=400,
                content={"error": "too_many_products", "limit": 20},
            )
    try:
        return await _run_realtime(fetch_realtime_sge, product_keys=product_keys)
    except _asyncio.TimeoutError:
        return JSONResponse(status_code=504, content={"error": "realtime_upstream_timeout"})
    except Exception as e:  # noqa: B902
        return safe_error("realtime_sge_upstream_error", e, status=502)

@router.get("/sge/products")
async def api_realtime_sge_products():
    """返回 SGE 现货合约可选清单（ts_code + name + unit + secid）。"""
    items = [
        {"ts_code": k, "name": v["name"], "unit": v["unit"], "type": v["type"], "secid": v["secid"]}
        for k, v in _SGE_PRODUCT_MAP.items()
    ]
    return {"total": len(items), "items": items}

@router.get("/hsgt")
async def api_realtime_hsgt(
    trade_date: str | None = Query(
        None,
        description="YYYYMMDD 单日。空值返回今天。当日数据通常 A 股收盘后 17:00 才有定型。",
    ),
):
    """沪深港通（北向 + 南向）当日净买额（单位：亿元）。

    替代 Tushare moneyflow_hsgt（当前 4+ 天数据空）。
    数据源：东方财富 datacenter RPT_MUTUAL_DEAL_HISTORY。
    """
    if fetch_hsgt_today is None:
        return JSONResponse(status_code=503, content={"error": "realtime_hsgt_unavailable"})
    try:
        return await _run_realtime(fetch_hsgt_today, trade_date)
    except _asyncio.TimeoutError:
        return JSONResponse(status_code=504, content={"error": "realtime_upstream_timeout"})
    except Exception as e:  # noqa: B902
        return safe_error("realtime_hsgt_upstream_error", e, status=502)

@router.get("/hsgt/history")
async def api_realtime_hsgt_history(
    start_date: str = Query(..., description="YYYYMMDD 起始日"),
    end_date: str = Query(..., description="YYYYMMDD 终止日"),
):
    """沪深港通日数据历史回溯。replaces tushare moneyflow_hsgt 的 N 天窗口查询。"""
    if fetch_hsgt_history is None:
        return JSONResponse(status_code=503, content={"error": "realtime_hsgt_unavailable"})
    try:
        return await _run_realtime(fetch_hsgt_history, start_date, end_date)
    except _asyncio.TimeoutError:
        return JSONResponse(status_code=504, content={"error": "realtime_upstream_timeout"})
    except Exception as e:  # noqa: B902
        return safe_error("realtime_hsgt_upstream_error", e, status=502)

@router.get("/hsgt/intraday")
async def api_realtime_hsgt_intraday():
    """盘中实时北向/南向（4 方向额度+实时净买）。盘后 status=3 时数据归零，仅盘中可信。"""
    if fetch_hsgt_realtime_kamt is None:
        return JSONResponse(status_code=503, content={"error": "realtime_hsgt_unavailable"})
    try:
        return await _run_realtime(fetch_hsgt_realtime_kamt)
    except _asyncio.TimeoutError:
        return JSONResponse(status_code=504, content={"error": "realtime_upstream_timeout"})
    except Exception as e:  # noqa: B902
        return safe_error("realtime_hsgt_upstream_error", e, status=502)

@router.get("/market-breadth")
async def api_realtime_market_breadth():
    """全市场涨跌家数 + 两市成交额（腾讯批量实时，60s 缓存）。tushare 当日盘中不出数的补位源。"""
    if fetch_market_breadth is None:
        return JSONResponse(status_code=503, content={"error": "realtime_market_breadth_unavailable"})
    try:
        return await _run_realtime(fetch_market_breadth, name="market-breadth")
    except _asyncio.TimeoutError:
        return JSONResponse(status_code=504, content={"error": "realtime_upstream_timeout"})
    except Exception as e:  # noqa: B902
        return safe_error("realtime_market_breadth_upstream_error", e, status=502)

@router.get("/market-flow")
async def api_realtime_market_flow():
    """全市场主力资金流（同花顺即时，5200+ 只，120s 缓存）。akshare 拉取约 16s，超时给 45s。"""
    if fetch_market_flow is None:
        return JSONResponse(status_code=503, content={"error": "realtime_market_flow_unavailable"})
    try:
        return await _run_realtime(fetch_market_flow, name="market-flow")
    except _asyncio.TimeoutError:
        return JSONResponse(status_code=504, content={"error": "realtime_upstream_timeout"})
    except Exception as e:  # noqa: B902
        return safe_error("realtime_market_flow_upstream_error", e, status=502)
