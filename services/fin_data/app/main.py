#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
同花快讯查询 API：提供 HTTP 服务与命令行查询。

HTTP 服务（需安装 fastapi、uvicorn）：
  python3 -m uvicorn app.main:app --reload --host 0.0.0.0 --port 8000

命令行查询（不依赖 FastAPI）：
  python3 -m app.main list 2026-03-11
  python3 -m app.main range 2026-03-10 2026-03-11
  python3 -m app.main premarket 2026-03-11
  python3 -m app.main search 原油 --limit 5
  python3 -m app.main latest --limit 10
  python3 -m app.main get 4072827
  python3 -m app.main dates
"""

import argparse
import json
import sys
from collections import defaultdict
from time import time

from core.db import (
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
    from fastapi.responses import JSONResponse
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

    # OnePage browser assets are intentionally mounted under a namespaced
    # path so they do not collide with the dashboard's historical /static URL.
    app.mount(
        "/onepage/static",
        StaticFiles(directory=os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "onepage", "static")),
        name="onepage-static",
    )

    # 进程内请求计数器（不落盘，不阻塞，O(1)）
    _request_stats = defaultdict(int)
    _stat_start = time()

    @app.middleware("http")
    async def count_requests(request: Request, call_next):
        path = request.url.path
        # 只统计 /api/ 路径
        # health_probe.py 是独立监控流量，带 X-Fin-Data-Probe: 1，
        # 不计入用户/Dashboard 使用率统计。
        is_probe = request.headers.get("X-Fin-Data-Probe") == "1"
        if path.startswith("/api/") and not is_probe:
            _request_stats[path] += 1
        return await call_next(request)

    @app.get("/api/v1/admin/stats/usage")
    async def usage_stats():
        elapsed = max(time() - _stat_start, 1)
        total = sum(_request_stats.values())
        top = sorted(_request_stats.items(), key=lambda x: -x[1])[:50]
        return {
            "elapsed_sec": round(elapsed),
            "total_requests": total,
            "unique_paths": len(_request_stats),
            "top_50": [
                {"path": p, "count": c, "rpm": round(c / elapsed * 60, 2)}
                for p, c in top
            ],
        }

    @app.post("/api/v1/admin/stats/reset")
    async def reset_stats():
        global _stat_start
        _request_stats.clear()
        _stat_start = time()
        return {"ok": True}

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
        from core.db_connection import DatabaseUnavailableError

        database_unavailable = isinstance(exc, DatabaseUnavailableError)
        body = {
            "error": "database_unavailable" if database_unavailable else "internal_server_error",
            "trace_id": trace_id,
        }
        if os.getenv("FIN_DATA_DEV") == "1":
            body["detail"] = str(exc)
            body["path"] = str(request.url.path)
        return JSONResponse(status_code=503 if database_unavailable else 500, content=body)

    # ---- /api/v1/cron/* 端点（已抽到 cron_routes.py） ----
    # build_router 内部按 cron_store/scheduler 是否可加载决定挂完整 9 端点
    # router 还是退化 stub。available 标志被下面 startup/shutdown hook 用来
    # 决定是否启停 scheduler。
    from routes.cron_routes import build_router as _build_cron_router
    _cron_router, _cron_available = _build_cron_router()
    app.include_router(_cron_router)

    # ---- /api/v1/jobs/* 任务引擎（Phase 3）----
    try:
        from routes.jobs_routes import router as jobs_router
        app.include_router(jobs_router)
    except Exception as _exc:  # noqa: BLE001
        print(f"[query_api] jobs_router not mounted: {_exc}", flush=True)

    # ---- /api/v1/quality/* 质量巡检（Phase 3）----
    try:
        from routes.quality_routes import router as quality_router
        app.include_router(quality_router)
    except Exception as _exc:  # noqa: BLE001
        print(f"[query_api] quality_router not mounted: {_exc}", flush=True)

    # ---- /api/v1/realtime/* 端点（已抽到 realtime_routes.py） ----
    from routes.realtime_routes import router as realtime_router
    app.include_router(realtime_router)

    # 可扩展数据源 API（/api/v1/sources）
    from routes.api_routes import router as sources_router
    app.include_router(sources_router)
    # 策略 API（/api/v1/strategies）
    from routes.strategy_routes import router as strategy_router
    app.include_router(strategy_router)
    # 模拟交易 API（/api/v1/paper-trade）
    from routes.paper_trade_routes import router as paper_trade_router
    app.include_router(paper_trade_router)
    # 红K短波监控聚合 API（/api/v1/redk-short-wave）
    from routes.redk_monitor_routes import router as redk_monitor_router
    app.include_router(redk_monitor_router)
    # 情绪分析 API（/api/v1/sentiment）
    from routes.sentiment_routes import router as sentiment_router
    app.include_router(sentiment_router)

    # 红K线统计 API（/api/v1/kline）
    from routes.kline_routes import router as kline_router
    app.include_router(kline_router)
    # 行业龙头股池 API（/api/v1/industry-leaders）
    from industry_leaders.routes import router as industry_leaders_router
    app.include_router(industry_leaders_router)

    # 投资决策模型 API（/api/v1/decision）
    from routes.decision_routes import router as decision_router
    app.include_router(decision_router)

    # Web quote fallback API（/api/v1/web/quote）— yfinance Yahoo Finance 数据补 Tushare 缺口
    try:
        from routes.web_quote_routes import router as web_quote_router
        app.include_router(web_quote_router)
    except Exception as _exc:  # noqa: BLE001
        print(f"[query_api] web_quote_router not mounted: {_exc}", flush=True)

    # XTick 2026-09-04 起停采；路由仅保留历史查询/第三方读穿兼容与显式降级。
    try:
        from routes.xtick_routes import router as xtick_router
        app.include_router(xtick_router)
    except Exception as _exc:  # noqa: BLE001
        print(f"[query_api] xtick_router not mounted: {_exc}", flush=True)

    # Finnhub 海外数据 API（/api/v1/finnhub）
    try:
        from routes.finnhub_routes import router as finnhub_router
        app.include_router(finnhub_router)
    except Exception as _exc:  # noqa: BLE001
        print(f"[query_api] finnhub_router not mounted: {_exc}", flush=True)

    # 盈米 MCP 工具代理 API（/api/v1/qieman）
    try:
        from routes.qieman_routes import router as qieman_router
        app.include_router(qieman_router)
    except Exception as _exc:  # noqa: BLE001
        print(f"[query_api] qieman_router not mounted: {_exc}", flush=True)

    # Tushare ETF API（/api/v1/tushare/etf）
    from routes.tushare_etf_routes import router as tushare_etf_router
    app.include_router(tushare_etf_router)

    # Tushare 公募基金 API（/api/v1/tushare/fund）
    from routes.tushare_fund_routes import router as tushare_fund_router
    app.include_router(tushare_fund_router)

    # Tushare 现货黄金 + 外汇 API（/api/v1/tushare/spot/* + /fx/*）
    from routes.tushare_spot_fx_routes import router as tushare_spot_fx_router
    app.include_router(tushare_spot_fx_router)

    # Tushare A 股·基础+行情 API（/api/v1/tushare/stock/*，B1）
    from routes.tushare_stock_routes import router as tushare_stock_router
    app.include_router(tushare_stock_router)

    # Tushare A 股·行情辅助 API（/api/v1/tushare/stock/*，B1.5）
    from routes.tushare_stock_aux_routes import router as tushare_stock_aux_router
    app.include_router(tushare_stock_aux_router)

    # Tushare A 股·财务 API（/api/v1/tushare/fina/*，B2）
    from routes.tushare_fina_routes import router as tushare_fina_router
    app.include_router(tushare_fina_router)

    # Tushare A 股·资金/通道 API（/api/v1/tushare/flow/*，B3）
    from routes.tushare_flow_routes import router as tushare_flow_router
    app.include_router(tushare_flow_router)

    # Tushare 港股 + 港股通 API（/api/v1/tushare/hk/*，B4）
    from routes.tushare_hk_routes import router as tushare_hk_router
    app.include_router(tushare_hk_router)

    # Tushare 美股 API（/api/v1/tushare/us/*，B5）
    from routes.tushare_us_routes import router as tushare_us_router
    app.include_router(tushare_us_router)

    # Tushare 指数 API（/api/v1/tushare/index/*，C1）
    from routes.tushare_index_routes import router as tushare_index_router
    app.include_router(tushare_index_router)

    # Tushare 期货 + 期权 API（/api/v1/tushare/fut/* + /opt/*，C2）
    from routes.tushare_futopt_routes import (
        fut_router as tushare_fut_router,
        opt_router as tushare_opt_router,
    )
    app.include_router(tushare_fut_router)
    app.include_router(tushare_opt_router)

    # Tushare 利率 + 国债收益率 API（/api/v1/tushare/rate/*，C3a）
    from routes.tushare_rate_routes import router as tushare_rate_router
    app.include_router(tushare_rate_router)

    # Tushare 可转债 + 债券回购 + 柜台 API（/api/v1/tushare/cb/* + /bond/*，C3b）
    from routes.tushare_cbbond_routes import (
        cb_router as tushare_cb_router,
        bond_router as tushare_bond_router,
    )
    app.include_router(tushare_cb_router)
    app.include_router(tushare_bond_router)

    # Tushare 宏观经济 API（/api/v1/tushare/macro/*，C4）
    from routes.tushare_macro_routes import router as tushare_macro_router
    app.include_router(tushare_macro_router)

    # Tushare 量化因子库（目录、值缓存、分页与日更回退）
    from routes.tushare_factor_routes import router as tushare_factor_router
    app.include_router(tushare_factor_router)

    # Tushare 全量参考缺口（90 个静态白名单端点，共享既有 client pool）
    from routes.tushare_extended_routes import router as tushare_extended_router
    app.include_router(tushare_extended_router)

    # 问财宏观自然语言查询（/api/v1/macro/query）
    try:
        from routes.iwencai_macro_routes import router as iwencai_macro_router
        app.include_router(iwencai_macro_router)
    except Exception as _exc:  # noqa: BLE001
        print(f"[query_api] iwencai_macro_router not mounted: {_exc}", flush=True)

    # ---- 启动状态跟踪 ----
    # _startup_status 已迁到 _runtime_state 模块，让 health_routes 也能读
    from core._runtime_state import startup_status as _startup_status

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
            from core.db import init_db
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

        # 2.5) 日线镜像层（data_mirror）
        try:
            from data_mirror import ensure_mirror_tables
            ensure_mirror_tables()
            log.info("fin-data: 日线镜像表 (mirror_*) 初始化完成")
        except Exception as e:
            log.warning("fin-data: 日线镜像表初始化失败（非致命）: %s", e)
            errors.append(f"data_mirror.ensure_tables: {e}")

        # 3) 定时任务（可选组件，失败不影响核心 API）
        if _cron_available:
            try:
                from cron.cron_store import init_cron_tables
                from cron.scheduler import get_scheduler, start_scheduler
                init_cron_tables()
                start_scheduler()
                log.info("fin-data: 定时任务调度器已启动")
                # 3.5) 把 data_mirror 的每日盘后增量 cron 挂到同一个 scheduler
                try:
                    from data_mirror import register_cron as _mirror_register_cron
                    if _mirror_register_cron(get_scheduler()):
                        log.info("fin-data: 日线镜像 cron 已注册 (mon-fri 21:00)")
                except Exception as e:
                    log.warning("fin-data: 日线镜像 cron 注册失败（非致命）: %s", e)
            except Exception as e:
                log.warning("fin-data: 定时任务调度器启动失败（非致命）: %s", e)

        # 3.6) Phase3 任务引擎 worker（与 cron 解耦，API 创建的任务也能跑）
        try:
            from jobs.job_worker import start_worker
            start_worker()
            log.info("fin-data: ops job worker 已启动")
        except Exception as e:
            log.warning("fin-data: job worker 启动失败（非致命）: %s", e)

        # 4) SQLite WAL 模式（多读并发更稳定）
        try:
            from core.db import get_connection
            with get_connection() as conn:
                conn.execute("PRAGMA journal_mode=WAL")
                conn.execute("PRAGMA busy_timeout=10000")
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
    async def shutdown():
        try:
            from jobs.job_worker import stop_worker
            stop_worker()
        except Exception:
            pass
        if _cron_available:
            try:
                from cron.scheduler import shutdown_scheduler
                shutdown_scheduler()
            except Exception:
                pass
        try:
            from composite_routes._fetchers import close_client
            await close_client()
        except Exception:
            pass

    # ---- /health 端点（已抽到 health_routes.py） ----
    from routes.health_routes import router as health_router
    app.include_router(health_router)

    # ---- / 端点 ──────────────────────────────────────────────
    # 2026-05-08：fin-data 前端已合并入 dashboard（apps/dashboard/static/findata/），
    # 由 dashboard 的 /api/findata/* 反代回本服务，浏览器永远不直接打 :8000。
    # fin-data 自身只 serve 一个极简 / 状态页（用于人工 curl / 健康检查），
    # /static 完全退役。
    # 2026-05-09：cz100 等报告产物从 services/fin_data/static/reports/ 改名
    # services/fin_data/reports/（顶层），fin-data 不再有 static/ 目录；
    # dashboard 通过 FIN_DATA_REPORTS_DIR env 读这个目录。
    @app.get("/")
    def _root_status():
        return JSONResponse({
            "service": "fin-data",
            "status": "ok",
            "ui": "merged into dashboard at :8001/?#findata (proxied via /api/findata/*)",
            "docs": "/docs",
        })

    # ---- /flash 系列端点（已抽到 flash_routes.py） ----
    from routes.flash_routes import router as flash_router
    app.include_router(flash_router)

    # ---- ASPD：A 股直连数据源（非 Tushare） ----
    # 覆盖 fin-data 现有 Tushare/爬虫库没有的能力：东财研报 / F10 / 分钟资金流 /
    # 巨潮公告 / 同花顺一致预期 / 全球资讯 / mootdx 实时盘口 / iwencai NL 搜索。
    # 所有东财接口走 aspd_em_client.em_get() 防封节流。
    # 上游失败 → 503（路由内 catch EmHttpError），不是 500。
    from aspd_routes import router as aspd_router
    app.include_router(aspd_router)

    # ---- composite：复合视图层（dossier 家族） ----
    # 对标 mx_data 的"一次拿全套"体验，但走本地 fin-data 数据栈。
    # 各 dossier 内部 asyncio.gather 并发拉 4-8 个子接口，字段级降级。
    try:
        from composite_routes import router as composite_router
        app.include_router(composite_router)
    except Exception as _exc:  # noqa: BLE001
        print(f"[query_api] composite_router not mounted: {_exc}", flush=True)

    # OnePage 个股投研报告聚合 API（/api/v1/composite/onepage）
    try:
        from onepage.routes import page_router as onepage_page_router
        from onepage.routes import router as onepage_router
        from onepage.interpret import router as onepage_interpret_router
        app.include_router(onepage_router)
        app.include_router(onepage_page_router)
        app.include_router(onepage_interpret_router)
    except Exception as _exc:  # noqa: BLE001
        print(f"[query_api] onepage_router not mounted: {_exc}", flush=True)

    # ---- 美股温度指数：Yahoo 10y history + VIX 四因子温度 ----
    from composite_routes.us_temperature import router as us_temperature_router
    app.include_router(us_temperature_router)

    # ---- data_mirror：管理端点（/stats /refresh） ----
    from data_mirror import mirror_router
    app.include_router(mirror_router)

    # ---- us_backtest：美股牛熊回测 ----
    from us_backtest.routes import router as us_backtest_router
    app.include_router(us_backtest_router)

if __name__ == "__main__":
    exit(main())
