#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
同花快讯查询 API：提供 HTTP 服务与命令行查询。

HTTP 服务（需安装 fastapi、uvicorn）：
  python3 -m uvicorn query_api:app --reload --host 0.0.0.0 --port 8000

命令行查询（不依赖 FastAPI）：
  python3 query_api.py list 2026-03-11
  python3 query_api.py range 2026-03-10 2026-03-11
  python3 query_api.py premarket 2026-03-11
  python3 query_api.py search 原油 --limit 5
  python3 query_api.py latest --limit 10
  python3 query_api.py get 4072827
  python3 query_api.py dates
"""

import argparse
import json
import sys

from db import (
    count_by_date,
    get_by_id,
    get_latest,
    list_by_date,
    list_by_date_range,
    list_dates,
    list_premarket,
    search,
)

# 尝试导入 FastAPI，未安装时仅提供 CLI
try:
    from fastapi import FastAPI, Query, Request
    from fastapi.responses import FileResponse, JSONResponse, HTMLResponse
    from fastapi.staticfiles import StaticFiles
    HAS_FASTAPI = True
except ImportError:
    HAS_FASTAPI = False

import os


def _serialize_item(item: dict) -> dict:
    """对外输出时统一字段名（保留 createTime/updateTime）。"""
    return item


def cli_list(date_str: str) -> None:
    data = list_by_date(date_str)
    print(json.dumps({"date": date_str, "count": len(data), "items": data}, ensure_ascii=False, indent=2))


def cli_range(start: str, end: str) -> None:
    data = list_by_date_range(start, end)
    print(json.dumps({"start": start, "end": end, "count": len(data), "items": data}, ensure_ascii=False, indent=2))


def cli_premarket(date_str: str) -> None:
    data = list_premarket(date_str)
    print(json.dumps({"date": date_str, "premarket_count": len(data), "items": data}, ensure_ascii=False, indent=2))


def cli_search(keyword: str, limit: int) -> None:
    data = search(keyword, limit=limit)
    print(json.dumps({"keyword": keyword, "count": len(data), "items": data}, ensure_ascii=False, indent=2))


def cli_latest(limit: int) -> None:
    data = get_latest(limit=limit)
    print(json.dumps({"count": len(data), "items": data}, ensure_ascii=False, indent=2))


def cli_get(flash_id: int) -> None:
    item = get_by_id(flash_id)
    if item is None:
        print(json.dumps({"error": "not_found", "id": flash_id}, ensure_ascii=False))
        sys.exit(1)
    print(json.dumps(item, ensure_ascii=False, indent=2))


def cli_dates() -> None:
    dates = list_dates()
    print(json.dumps({"dates": dates, "count": len(dates)}, ensure_ascii=False, indent=2))


def main() -> int:
    ap = argparse.ArgumentParser(description="同花快讯查询 CLI")
    sub = ap.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list", help="按日期查询")
    p_list.add_argument("date", help="YYYY-MM-DD")
    p_list.set_defaults(fn=lambda a: cli_list(a.date))

    p_range = sub.add_parser("range", help="按日期范围查询")
    p_range.add_argument("start", help="起始日期 YYYY-MM-DD")
    p_range.add_argument("end", help="结束日期 YYYY-MM-DD")
    p_range.set_defaults(fn=lambda a: cli_range(a.start, a.end))

    p_pre = sub.add_parser("premarket", help="盘前快讯")
    p_pre.add_argument("date", help="YYYY-MM-DD")
    p_pre.set_defaults(fn=lambda a: cli_premarket(a.date))

    p_search = sub.add_parser("search", help="关键词搜索")
    p_search.add_argument("keyword", help="关键词")
    p_search.add_argument("--limit", type=int, default=100, help="最多条数")
    p_search.set_defaults(fn=lambda a: cli_search(a.keyword, a.limit))

    p_latest = sub.add_parser("latest", help="最新 N 条")
    p_latest.add_argument("--limit", type=int, default=20, help="条数")
    p_latest.set_defaults(fn=lambda a: cli_latest(a.limit))

    p_get = sub.add_parser("get", help="按 id 查询单条")
    p_get.add_argument("flash_id", type=int, metavar="id", help="快讯 id")
    p_get.set_defaults(fn=lambda a: cli_get(a.flash_id))

    p_dates = sub.add_parser("dates", help="已有数据日期列表")
    p_dates.set_defaults(fn=lambda a: cli_dates())

    args = ap.parse_args()
    args.fn(args)
    return 0


# --------------- FastAPI 应用（可选） ---------------

if HAS_FASTAPI:
    app = FastAPI(title="财经数据查询", description="快讯检索 / 盘前快讯与定时任务管理")

    from _error_utils import safe_error

    # ─── 独立线程池：实时上游调用 ─────────────────────────────
    # FastAPI 把同步 `def` 路由扔到默认 threadpool（40 workers），SQLite 查询、
    # realtime 上游 HTTP 请求都共用。当贵金属页 1Hz 轮询 + 多个同时在线
    # 用户时，realtime 请求会打满默认池，连累 db 查询排队。这里给 realtime
    # 单独一个池——就算被打满，db 查询仍走默认池，互不干扰。
    import asyncio as _asyncio
    from concurrent.futures import ThreadPoolExecutor as _TPE
    _REALTIME_POOL = _TPE(max_workers=8, thread_name_prefix="realtime")
    _REALTIME_TIMEOUT = float(os.getenv("FIN_DATA_REALTIME_TIMEOUT", "10"))

    async def _run_realtime(fn, *args, **kwargs):
        """把同步上游调用 schedule 到独立池 + 强制超时上限。"""
        loop = _asyncio.get_event_loop()
        fut = loop.run_in_executor(_REALTIME_POOL, lambda: fn(*args, **kwargs))
        return await _asyncio.wait_for(fut, timeout=_REALTIME_TIMEOUT)

    # ---- CORS：显式而保守 ----
    # 安全模型：本服务的鉴权完全靠 token（header / cookie / ?token=）+ localhost
    # 旁路。CORS 是浏览器侧的额外护栏，跟 token 是正交的两件事：
    #   * 没 CORS 配置时，浏览器对未在 SOP 内的跨站请求会拦——这本身已较安全
    #   * 但一旦有人后续给 allow_origins=["*"] 又同时 allow_credentials=True，
    #     等于把 cookie 鉴权全交出去——这是经典的 foot-gun
    #
    # 因此：默认空白名单（任何跨站请求都被浏览器拦），运维通过环境变量
    # FIN_DATA_CORS_ORIGINS=https://a.example,https://b.example 显式开。
    # 我们绝不允许 "*" + credentials 同时存在 —— 强制断言。
    from fastapi.middleware.cors import CORSMiddleware as _CORSMiddleware
    _cors_raw = os.getenv("FIN_DATA_CORS_ORIGINS", "").strip()
    _cors_origins = [o.strip() for o in _cors_raw.split(",") if o.strip()] if _cors_raw else []
    if _cors_origins:
        if "*" in _cors_origins:
            # 不允许通配——即便不允许 credentials，明确的 origin 也比 * 安全
            raise RuntimeError(
                "FIN_DATA_CORS_ORIGINS=* is rejected; list explicit origins"
            )
        app.add_middleware(
            _CORSMiddleware,
            allow_origins=_cors_origins,
            allow_credentials=True,  # cookie / token cookie 流程要带凭证
            allow_methods=["GET", "POST", "PUT", "DELETE", "PATCH", "OPTIONS"],
            allow_headers=["X-Fin-Data-Token", "Content-Type", "Authorization"],
        )

    # ---- 全局异常处理器：未被路由 try-except 捕获的异常统一返回 500 JSON ----
    import logging as _logging
    import secrets as _secrets
    import traceback as _traceback
    import uuid as _uuid
    from pathlib import Path as _Path
    _api_logger = _logging.getLogger("fin-data.api")

    # ─── Token 鉴权（来自 localhost 的请求免 token） ──────────
    # 设计目标：
    #   1. 整个 API 在外网必须 token 才能访问
    #   2. 本机 skill / agent 通过 http://localhost:8000 / 127.0.0.1 调用免 token
    #      —— 这是基于"本机进程已经有读 token 文件的权限，再走 HTTP 拿一次没意义"
    #   3. 浏览器外网入口：?token=xxx 一次性进入 → HttpOnly cookie 落地
    #
    # 注意：本机 / 局域网 / 反代后真实客户端的判定靠 request.client.host。
    # 当前部署没有反代；将来如果加 nginx 反代，需要让 nginx 在 conf 里通过
    # ProxyHeaders 中间件传 X-Real-IP，或显式禁用 localhost 旁路。
    _TOKEN_FILE = _Path(os.getenv(
        "FIN_DATA_TOKEN_FILE",
        os.path.expanduser("~/.fin-data/token"),
    ))
    _COOKIE_NAME = "fin_data_token"
    _HEADER_NAME = "X-Fin-Data-Token"
    _TRUSTED_IPS = {"127.0.0.1", "::1", "localhost"}

    def _load_or_create_token() -> str:
        if _TOKEN_FILE.exists():
            try:
                t = _TOKEN_FILE.read_text().strip()
                if t:
                    return t
            except OSError:
                pass
        _TOKEN_FILE.parent.mkdir(parents=True, exist_ok=True)
        token = _secrets.token_urlsafe(32)
        _TOKEN_FILE.write_text(token)
        try:
            _TOKEN_FILE.chmod(0o600)
            _TOKEN_FILE.parent.chmod(0o700)
        except OSError:
            pass
        return token

    FIN_DATA_TOKEN = _load_or_create_token()

    def _is_localhost(request) -> bool:
        if not request.client:
            return False
        return request.client.host in _TRUSTED_IPS

    def _auth_ok(request) -> bool:
        """Token 在 header / cookie / ?token= 之一即可。常量时间比较防 timing。"""
        hdr = request.headers.get(_HEADER_NAME)
        if hdr and _secrets.compare_digest(hdr, FIN_DATA_TOKEN):
            return True
        cookie = request.cookies.get(_COOKIE_NAME)
        if cookie and _secrets.compare_digest(cookie, FIN_DATA_TOKEN):
            return True
        q = request.query_params.get("token")
        if q and _secrets.compare_digest(q, FIN_DATA_TOKEN):
            return True
        return False

    # SECURITY: keep this page intentionally minimal. Don't reveal port,
    # service architecture, localhost-bypass behavior, or token file path —
    # an unauthenticated visitor learning these would gain useful intel for
    # SSRF / lateral-move attacks. The operator already knows where to find
    # the token (out-of-band).
    _LOGIN_HTML = """<!DOCTYPE html><html><head><meta charset="utf-8"><title>Authentication required</title>
<style>body{font-family:system-ui,sans-serif;background:#0e0e10;color:#eee;display:flex;align-items:center;justify-content:center;min-height:100vh;margin:0}
.box{background:#1a1a1d;border:1px solid #2a2a2e;padding:24px 32px;border-radius:8px;max-width:420px}
h1{margin-top:0;font-size:18px}p{color:#aaa;line-height:1.5;font-size:14px}
input{background:#0e0e10;color:#eee;border:1px solid #2a2a2e;padding:8px 12px;border-radius:4px;width:100%;font-family:monospace;font-size:13px;box-sizing:border-box;margin:8px 0}
button{background:#0066cc;color:#fff;border:none;padding:8px 16px;border-radius:4px;cursor:pointer}</style></head>
<body><div class="box"><h1>🔐 Authentication required</h1>
<p>Enter access token to continue.</p>
<form method="get" action="/"><input name="token" placeholder="token" autofocus required><button type="submit">Sign in</button></form>
</div></body></html>"""

    @app.middleware("http")
    async def _auth_middleware(request, call_next):
        path = request.url.path
        # 静态资源开放（CSS/JS 不藏 token）
        if path.startswith("/static/") or path == "/favicon.ico":
            return await call_next(request)
        # localhost 旁路：本机 skill / agent / 调试都直接放行
        if _is_localhost(request):
            return await call_next(request)
        # API：缺 token → 401
        if path.startswith("/api/") or path.startswith("/flash") or path == "/health":
            if not _auth_ok(request):
                return JSONResponse({"error": "unauthorized"}, status_code=401)
            return await call_next(request)
        # 其它（含 /）：未授权显示登录；?token= 命中后落 cookie + 重定向
        if _auth_ok(request):
            q_token = request.query_params.get("token")
            if q_token and _secrets.compare_digest(q_token, FIN_DATA_TOKEN):
                from fastapi.responses import RedirectResponse as _RR
                resp = _RR(url=path, status_code=302)
                resp.set_cookie(
                    key=_COOKIE_NAME, value=FIN_DATA_TOKEN,
                    httponly=True, samesite="lax",
                    max_age=60 * 60 * 24 * 30,
                )
                return resp
            return await call_next(request)
        from fastapi.responses import HTMLResponse as _HR
        return _HR(_LOGIN_HTML, status_code=401)


    @app.exception_handler(Exception)
    async def _global_exception_handler(request, exc):
        # SECURITY: 给客户端返回 trace_id 而不是 str(exc) —— 后者会泄漏
        # SQL 片段、内部模块路径、文件名等信息。开发期需要细节时设
        # FIN_DATA_DEV=1，仅在该模式下回 detail。trace_id 一定记日志，
        # 操作员可据此 grep 找完整 trace。
        trace_id = _uuid.uuid4().hex[:12]
        _api_logger.error(
            "[trace=%s] Unhandled exception on %s %s: %s\n%s",
            trace_id, request.method, request.url.path, exc,
            _traceback.format_exc(),
        )
        body = {
            "error": "internal_server_error",
            "trace_id": trace_id,
        }
        if os.getenv("FIN_DATA_DEV") == "1":
            body["detail"] = str(exc)
            body["path"] = str(request.url.path)
        return JSONResponse(status_code=500, content=body)

    # 实时行情 API：指数与个股统一查询（不依赖本地数据库）
    try:
        from realtime_quotes import fetch_realtime_quotes
    except Exception:
        fetch_realtime_quotes = None  # type: ignore[assignment]

    # 实时条件选股 API：通过海通选股平台获取实时选股结果（不依赖本地数据库）
    try:
        from realtime_conditions import fetch_realtime_conditions
    except Exception:
        fetch_realtime_conditions = None  # type: ignore[assignment]

    # 贵金属实时价格 API：黄金价格网（伦敦金/银、铂钯、国内 T+D 等）
    try:
        from realtime_precious_metals import fetch_realtime_precious_metals
    except Exception:
        fetch_realtime_precious_metals = None  # type: ignore[assignment]

    # 定时任务 API：直接注册完整路径，避免 router 挂载导致 404
    def _register_cron_routes():
        try:
            from cron_store import (
                create_task,
                delete_task,
                get_log,
                get_task,
                list_logs,
                list_tasks,
                run_task_now,
                update_task,
            )
            from scheduler import reload_jobs
            # 管理密码依赖（对 cron 所有写操作 + 日志查看生效；未配置环境变量则一律 503）
            from cron_routes import require_admin_password
        except Exception as e:
            def _stub_list():
                return {"tasks": [], "_unavailable": True, "error": str(e)}
            app.add_api_route("/api/v1/cron/tasks", _stub_list, methods=["GET"])
            return False

        from fastapi import Depends
        from pydantic import BaseModel
        from typing import Optional as _Opt

        class TaskCreate(BaseModel):
            source_id: str
            cron_expr: str
            label: _Opt[str] = ""
            enabled: bool = True

        class TaskUpdate(BaseModel):
            cron_expr: _Opt[str] = None
            enabled: _Opt[bool] = None
            label: _Opt[str] = None

        _AUTH = [Depends(require_admin_password)]

        @app.get("/api/v1/cron/tasks", dependencies=_AUTH)
        def _cron_list_tasks():
            return {"tasks": list_tasks()}

        @app.post("/api/v1/cron/tasks", dependencies=_AUTH)
        def _cron_create_task(body: TaskCreate):
            try:
                task = create_task(
                    source_id=body.source_id,
                    cron_expr=body.cron_expr,
                    label=body.label or None,
                    enabled=body.enabled,
                )
                reload_jobs()
                return task
            except Exception as ex:
                return JSONResponse(status_code=400, content={"error": str(ex)})

        @app.get("/api/v1/cron/tasks/{task_id:int}", dependencies=_AUTH)
        def _cron_get_task(task_id: int):
            task = get_task(task_id)
            if not task:
                return JSONResponse(status_code=404, content={"error": "任务不存在"})
            return task

        @app.patch("/api/v1/cron/tasks/{task_id:int}", dependencies=_AUTH)
        def _cron_update_task(task_id: int, body: TaskUpdate):
            task = update_task(task_id, cron_expr=body.cron_expr, enabled=body.enabled, label=body.label)
            if not task:
                return JSONResponse(status_code=404, content={"error": "任务不存在"})
            reload_jobs()
            return task

        @app.delete("/api/v1/cron/tasks/{task_id:int}", dependencies=_AUTH)
        def _cron_delete_task(task_id: int):
            ok = delete_task(task_id)
            if not ok:
                return JSONResponse(status_code=404, content={"error": "任务不存在"})
            reload_jobs()
            return {"ok": True}

        @app.post("/api/v1/cron/tasks/{task_id:int}/run", dependencies=_AUTH)
        def _cron_run_task(task_id: int):
            task = get_task(task_id)
            if not task:
                return JSONResponse(status_code=404, content={"error": "任务不存在"})
            log_id = run_task_now(task_id)
            return {"task_id": task_id, "log_id": log_id, "message": "已提交执行"}

        @app.get("/api/v1/cron/tasks/{task_id:int}/logs", dependencies=_AUTH)
        def _cron_task_logs(
            task_id: int,
            limit: int = Query(50, ge=1, le=200),
            offset: int = Query(0, ge=0),
            status: str | None = Query(None),
        ):
            logs = list_logs(task_id=task_id, limit=limit, offset=offset, status=status)
            return {"task_id": task_id, "logs": logs}

        @app.get("/api/v1/cron/logs", dependencies=_AUTH)
        def _cron_logs_list(
            limit: int = Query(50, ge=1, le=200),
            offset: int = Query(0, ge=0),
            task_id: int | None = Query(None),
            status: str | None = Query(None),
        ):
            return {"logs": list_logs(task_id=task_id, limit=limit, offset=offset, status=status)}

        @app.get("/api/v1/cron/logs/{log_id:int}", dependencies=_AUTH)
        def _cron_get_log(log_id: int):
            log = get_log(log_id)
            if not log:
                return JSONResponse(status_code=404, content={"error": "日志不存在"})
            return log

        return True

    _cron_available = _register_cron_routes()

    @app.get("/api/v1/realtime/quotes")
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

    @app.get("/api/v1/realtime/conditions")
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

    @app.get("/api/v1/realtime/precious-metals")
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

    # 可扩展数据源 API（/api/v1/sources）
    from api_routes import router as sources_router
    app.include_router(sources_router)
    # 策略 API（/api/v1/strategies）
    from strategy_routes import router as strategy_router
    app.include_router(strategy_router)
    # 模拟交易 API（/api/v1/paper-trade）
    from paper_trade_routes import router as paper_trade_router
    app.include_router(paper_trade_router)
    # 情绪分析 API（/api/v1/sentiment）
    from sentiment_routes import router as sentiment_router
    app.include_router(sentiment_router)
    # 红K线统计 API（/api/v1/kline）
    from kline_routes import router as kline_router
    app.include_router(kline_router)
    # 行业龙头股池 API（/api/v1/industry-leaders）
    from industry_leaders.routes import router as industry_leaders_router
    app.include_router(industry_leaders_router)

    # 投资决策模型 API（/api/v1/decision）
    from decision_routes import router as decision_router
    app.include_router(decision_router)

    # Tushare ETF API（/api/v1/tushare/etf）
    from tushare_etf_routes import router as tushare_etf_router
    app.include_router(tushare_etf_router)

    # Tushare 公募基金 API（/api/v1/tushare/fund）
    from tushare_fund_routes import router as tushare_fund_router
    app.include_router(tushare_fund_router)

    # Tushare 现货黄金 + 外汇 API（/api/v1/tushare/spot/* + /fx/*）
    from tushare_spot_fx_routes import router as tushare_spot_fx_router
    app.include_router(tushare_spot_fx_router)

    # Tushare A 股·基础+行情 API（/api/v1/tushare/stock/*，B1）
    from tushare_stock_routes import router as tushare_stock_router
    app.include_router(tushare_stock_router)

    # Tushare A 股·行情辅助 API（/api/v1/tushare/stock/*，B1.5）
    from tushare_stock_aux_routes import router as tushare_stock_aux_router
    app.include_router(tushare_stock_aux_router)

    # Tushare A 股·财务 API（/api/v1/tushare/fina/*，B2）
    from tushare_fina_routes import router as tushare_fina_router
    app.include_router(tushare_fina_router)

    # Tushare A 股·资金/通道 API（/api/v1/tushare/flow/*，B3）
    from tushare_flow_routes import router as tushare_flow_router
    app.include_router(tushare_flow_router)

    # Tushare 港股 + 港股通 API（/api/v1/tushare/hk/*，B4）
    from tushare_hk_routes import router as tushare_hk_router
    app.include_router(tushare_hk_router)

    # Tushare 美股 API（/api/v1/tushare/us/*，B5）
    from tushare_us_routes import router as tushare_us_router
    app.include_router(tushare_us_router)

    # Tushare 指数 API（/api/v1/tushare/index/*，C1）
    from tushare_index_routes import router as tushare_index_router
    app.include_router(tushare_index_router)

    # Tushare 期货 + 期权 API（/api/v1/tushare/fut/* + /opt/*，C2）
    from tushare_futopt_routes import (
        fut_router as tushare_fut_router,
        opt_router as tushare_opt_router,
    )
    app.include_router(tushare_fut_router)
    app.include_router(tushare_opt_router)

    # Tushare 利率 + 国债收益率 API（/api/v1/tushare/rate/*，C3a）
    from tushare_rate_routes import router as tushare_rate_router
    app.include_router(tushare_rate_router)

    # Tushare 可转债 + 债券回购 + 柜台 API（/api/v1/tushare/cb/* + /bond/*，C3b）
    from tushare_cbbond_routes import (
        cb_router as tushare_cb_router,
        bond_router as tushare_bond_router,
    )
    app.include_router(tushare_cb_router)
    app.include_router(tushare_bond_router)

    # Tushare 宏观经济 API（/api/v1/tushare/macro/*，C4）
    from tushare_macro_routes import router as tushare_macro_router
    app.include_router(tushare_macro_router)

    # ---- 启动状态跟踪 ----
    _startup_status: dict = {"ok": False, "errors": [], "started_at": None}

    @app.on_event("startup")
    def startup():
        import logging
        from datetime import datetime, timezone, timedelta
        log = logging.getLogger("uvicorn.error")
        errors: list[str] = []
        _startup_status["started_at"] = datetime.now(
            timezone(timedelta(hours=8))
        ).strftime("%Y-%m-%dT%H:%M:%S+08:00")

        # 1) 主数据库
        try:
            from db import init_db
            init_db()
            log.info("fin-data: 数据库初始化完成")
        except Exception as e:
            log.exception("fin-data: 数据库初始化失败: %s", e)
            errors.append(f"db.init_db: {e}")

        # 2) 行业龙头池
        try:
            from industry_leaders import init_tables as init_industry_leaders
            init_industry_leaders()
            log.info("fin-data: 行业龙头池表初始化完成")
        except Exception as e:
            log.exception("fin-data: 行业龙头池表初始化失败: %s", e)
            errors.append(f"industry_leaders.init_tables: {e}")

        # 3) 定时任务（可选组件，失败不影响核心 API）
        if _cron_available:
            try:
                from cron_store import init_cron_tables
                from scheduler import start_scheduler
                init_cron_tables()
                start_scheduler()
                log.info("fin-data: 定时任务调度器已启动")
            except Exception as e:
                log.warning("fin-data: 定时任务调度器启动失败（非致命）: %s", e)

        # 4) SQLite WAL 模式（多读并发更稳定）
        try:
            from db import get_connection
            conn = get_connection()
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA busy_timeout=10000")
            conn.close()
            log.info("fin-data: SQLite WAL 模式已启用, busy_timeout=10s")
        except Exception as e:
            log.warning("fin-data: WAL 模式设置失败: %s", e)

        _startup_status["ok"] = len(errors) == 0
        _startup_status["errors"] = errors
        if errors:
            log.error("fin-data: 启动完成但有 %d 个组件失败: %s", len(errors), errors)
        else:
            log.info("fin-data: 全部组件启动成功 ✓")

    @app.on_event("shutdown")
    def shutdown():
        if not _cron_available:
            return
        try:
            from scheduler import shutdown_scheduler
            shutdown_scheduler()
        except Exception:
            pass

    # ---- /health 端点 ----
    @app.get("/health", tags=["system"])
    def health_check():
        """
        健康检查端点，返回服务状态。
        - 200: 正常
        - 503: 启动时有组件失败
        用于：负载均衡探活 / deploy.sh status / systemd ExecStartPost 自检
        """
        from db import get_connection
        checks = {"api": True, "database": False, "startup": _startup_status.get("ok", False)}
        db_error = None
        try:
            conn = get_connection()
            conn.execute("SELECT 1").fetchone()
            conn.close()
            checks["database"] = True
        except Exception as e:
            db_error = str(e)

        healthy = all(checks.values())
        result = {
            "status": "ok" if healthy else "degraded",
            "started_at": _startup_status.get("started_at"),
            "checks": checks,
            "startup_errors": _startup_status.get("errors") or [],
        }
        if db_error:
            result["db_error"] = db_error
        if not healthy:
            return JSONResponse(status_code=503, content=result)
        return result

    # 可视化页面：静态资源与首页
    _static_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
    if os.path.isdir(_static_dir):
        app.mount("/static", StaticFiles(directory=_static_dir), name="static")

        # HTML 入口禁止缓存（保证浏览器每次拿到最新 HTML，但 HTML 内引用的 CSS/JS
        # 带版本号，可以继续被 CDN/浏览器长缓存）
        _NO_CACHE_HEADERS = {
            "Cache-Control": "no-cache, no-store, must-revalidate",
            "Pragma": "no-cache",
            "Expires": "0",
        }

        @app.get("/")
        def serve_index(request: Request):
            """注入 window.FIN_DATA_TOKEN + 一段 fetch shim，让前端 XHR 自动
            带 X-Fin-Data-Token header。来自 localhost 时 token 字段也注入
            （即使本机跑也方便调试），但实际请求走 localhost 仍免 token。"""
            new_index = os.path.join(_static_dir, "new_index.html")
            if not os.path.isfile(new_index):
                return JSONResponse({"error": "new_index.html missing"}, 404)
            try:
                html = open(new_index, "r", encoding="utf-8").read()
            except OSError as e:
                return JSONResponse({"error": str(e)}, 500)
            inject = (
                f"<script>window.FIN_DATA_TOKEN={json.dumps(FIN_DATA_TOKEN)};"
                "(function(){const f=window.fetch;window.fetch=function(input,init){"
                "init=init||{};const url=typeof input==='string'?input:(input&&input.url)||'';"
                "if(url.indexOf('/api/')===0||url.indexOf('/flash')===0||"
                "url.indexOf(location.origin+'/api/')===0||url.indexOf(location.origin+'/flash')===0){"
                "const h=new Headers(init.headers||{});if(!h.has('X-Fin-Data-Token'))h.set('X-Fin-Data-Token',window.FIN_DATA_TOKEN);"
                "init.headers=h;init.credentials=init.credentials||'same-origin';}"
                "return f.call(this,input,init);};})();"
                "</script>"
            )
            if "</head>" in html:
                html = html.replace("</head>", inject + "</head>", 1)
            else:
                html = inject + html
            return HTMLResponse(html, headers=_NO_CACHE_HEADERS)

    @app.get("/flash")
    def api_list_by_date(
        date: str | None = Query(None, description="日期 YYYY-MM-DD"),
        start: str | None = Query(None, description="起始日期（与 end 一起用）"),
        end: str | None = Query(None, description="结束日期"),
    ):
        if date:
            items = list_by_date(date)
            return {"date": date, "count": len(items), "items": items}
        if start and end:
            try:
                items = list_by_date_range(start, end)
            except ValueError as e:
                # db.list_by_date_range 在窗口 > MAX_FLASH_RANGE_DAYS 时抛
                # ValueError 防 DoS——把它转成 400 让用户知道窗口超限。
                return JSONResponse(status_code=400, content={
                    "error": "invalid_request", "message": str(e)[:200],
                })
            return {"start": start, "end": end, "count": len(items), "items": items}
        return JSONResponse(
            status_code=400,
            content={"error": "请提供 date 或 (start, end)"},
        )

    @app.get("/flash/premarket")
    def api_premarket(date: str = Query(..., description="日期 YYYY-MM-DD")):
        items = list_premarket(date)
        return {"date": date, "premarket_count": len(items), "items": items}

    @app.get("/flash/search")
    def api_search(
        q: str = Query(..., description="关键词"),
        limit: int = Query(100, ge=1, le=500),
    ):
        items = search(q, limit=limit)
        return {"keyword": q, "count": len(items), "items": items}

    @app.get("/flash/latest")
    def api_latest(limit: int = Query(20, ge=1, le=200)):
        items = get_latest(limit=limit)
        return {"count": len(items), "items": items}

    @app.get("/flash/{flash_id:int}")
    def api_get_by_id(flash_id: int):
        item = get_by_id(flash_id)
        if item is None:
            return JSONResponse(status_code=404, content={"error": "not_found", "id": flash_id})
        return item

    @app.get("/flash/meta/dates")
    def api_dates():
        dates = list_dates()
        return {"dates": dates, "count": len(dates)}

    @app.get("/flash/meta/count")
    def api_count_by_date(date: str = Query(..., description="日期 YYYY-MM-DD")):
        n = count_by_date(date)
        return {"date": date, "count": n}


if __name__ == "__main__":
    exit(main())
