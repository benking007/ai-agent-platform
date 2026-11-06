"""fin-data HTTP 路由注册表。"""

from __future__ import annotations

import logging
from importlib import import_module
from typing import Iterable

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from app.tushare_brand import include_tushare_router

_logger = logging.getLogger("fin-data.api")


def _include_optional_routers(
    app: FastAPI,
    label: str,
    router_specs: Iterable[tuple[str, str]],
) -> bool:
    """加载可选 router，并统一记录导入或挂载时的降级原因。"""
    try:
        routers = [
            getattr(import_module(module_name), attribute)
            for module_name, attribute in router_specs
        ]
        for router in routers:
            app.include_router(router)
    except Exception as exc:  # noqa: BLE001 - optional component boundary
        _logger.warning(
            "[query_api] optional router %s not mounted: %s",
            label,
            exc,
            exc_info=True,
        )
        return False

    return True


def _include_optional_router(
    app: FastAPI,
    label: str,
    module_name: str,
    attribute: str = "router",
) -> bool:
    return _include_optional_routers(
        app,
        label,
        [(module_name, attribute)],
    )


def _root_status():
    return JSONResponse(
        {
            "service": "fin-data",
            "status": "ok",
            "ui": (
                "merged into dashboard at :8001/?#findata "
                "(proxied via /api/findata/*)"
            ),
            "docs": "/docs",
        }
    )


def register_routers(app: FastAPI) -> bool:
    """按历史顺序注册全部路由，返回 cron 组件是否可用。"""
    from routes.cron_routes import build_router

    cron_router, cron_available = build_router()
    app.include_router(cron_router)

    _include_optional_router(app, "jobs_router", "routes.jobs_routes")
    _include_optional_router(app, "quality_router", "routes.quality_routes")
    _include_optional_router(app, "kaipanla_router", "kaipanla.routes")

    from routes.screen_badcase_routes import router as screen_badcase_router

    app.include_router(screen_badcase_router)

    from routes.realtime_routes import router as realtime_router

    app.include_router(realtime_router)

    from routes.screen_routes import router as screen_router

    app.include_router(screen_router)

    from routes.api_routes import router as sources_router

    app.include_router(sources_router)

    from routes.instrument_routes import router as instrument_router

    app.include_router(instrument_router)

    from routes.open_data_routes import router as open_data_router

    app.include_router(open_data_router)

    from routes.open_readiness_routes import router as open_readiness_router
    app.include_router(open_readiness_router)
    from routes.open_tail_routes import router as open_tail_router
    app.include_router(open_tail_router)
    from routes.open_remaining_macro_routes import router as open_remaining_macro_router
    from routes.open_remaining_text_routes import router as open_remaining_text_router
    from routes.open_research_product_routes import router as open_research_product_router
    app.include_router(open_remaining_macro_router)
    app.include_router(open_remaining_text_router)
    app.include_router(open_research_product_router)
    from routes.open_market_disclosure_routes import router as open_market_disclosure_router
    from routes.open_chain_native_routes import router as open_chain_native_router
    app.include_router(open_market_disclosure_router)
    app.include_router(open_chain_native_router)
    from routes.open_market_consensus_routes import router as open_market_consensus_router
    app.include_router(open_market_consensus_router)
    from routes.open_market_aggregate_routes import router as open_market_aggregate_router
    app.include_router(open_market_aggregate_router)
    from routes.open_hk_margin_routes import router as open_hk_margin_router
    app.include_router(open_hk_margin_router)
    from routes.open_stock_signals_routes import router as open_stock_signals_router
    app.include_router(open_stock_signals_router)
    from routes.open_cls_market_routes import router as open_cls_market_router
    app.include_router(open_cls_market_router)

    from routes.open_calendar_routes import router as open_calendar_router

    app.include_router(open_calendar_router)

    from routes.open_financial_routes import router as open_financial_router

    app.include_router(open_financial_router)

    from routes.open_search_routes import router as open_search_router

    app.include_router(open_search_router)

    from routes.open_etf_directory_routes import router as open_etf_directory_router

    app.include_router(open_etf_directory_router)

    from routes.open_fundamental_routes import router as open_fundamental_router
    from routes.open_product_routes import router as open_product_router
    from routes.open_economy_routes import router as open_economy_router
    from routes.open_fund_market_routes import router as open_fund_market_router
    from routes.open_text_product_routes import router as open_text_product_router
    from routes.open_market_product_routes import router as open_market_product_router
    from routes.open_cb_product_routes import router as open_cb_product_router
    from routes.open_supplementary_routes import router as open_supplementary_router
    app.include_router(open_fundamental_router)
    app.include_router(open_product_router)
    app.include_router(open_economy_router)
    app.include_router(open_fund_market_router)
    app.include_router(open_text_product_router)
    app.include_router(open_market_product_router)
    app.include_router(open_cb_product_router)
    app.include_router(open_supplementary_router)

    from routes.strategy_routes import router as strategy_router

    app.include_router(strategy_router)

    from routes.paper_trade_routes import router as paper_trade_router

    app.include_router(paper_trade_router)

    from routes.redk_monitor_routes import router as redk_monitor_router

    app.include_router(redk_monitor_router)

    from routes.sentiment_routes import router as sentiment_router

    app.include_router(sentiment_router)

    from routes.kline_routes import router as kline_router

    app.include_router(kline_router)

    from industry_leaders.routes import router as industry_leaders_router

    app.include_router(industry_leaders_router)

    from routes.decision_routes import router as decision_router

    app.include_router(decision_router)

    _include_optional_router(app, "web_quote_router", "routes.web_quote_routes")
    _include_optional_router(app, "xtick_router", "routes.xtick_routes")
    _include_optional_router(app, "finnhub_router", "routes.finnhub_routes")
    _include_optional_router(
        app,
        "futu_hk_realtime_router",
        "routes.futu_hk_realtime_routes",
    )
    _include_optional_router(app, "qieman_router", "routes.qieman_routes")

    # tushare 路由双挂：/api/v1/findata 公共前缀 + /api/v1/tushare 兼容别名。
    from routes.tushare_etf_routes import router as tushare_etf_router

    include_tushare_router(app, tushare_etf_router)

    from routes.tushare_fund_routes import router as tushare_fund_router

    include_tushare_router(app, tushare_fund_router)

    from routes.tushare_spot_fx_routes import router as tushare_spot_fx_router

    include_tushare_router(app, tushare_spot_fx_router)

    from routes.tushare_stock_routes import router as tushare_stock_router

    include_tushare_router(app, tushare_stock_router)

    from routes.tushare_stock_aux_routes import router as tushare_stock_aux_router

    include_tushare_router(app, tushare_stock_aux_router)

    from routes.tushare_fina_routes import router as tushare_fina_router

    include_tushare_router(app, tushare_fina_router)

    from routes.tushare_flow_routes import router as tushare_flow_router

    include_tushare_router(app, tushare_flow_router)

    from routes.tushare_hk_routes import router as tushare_hk_router

    include_tushare_router(app, tushare_hk_router)

    from routes.tushare_us_routes import router as tushare_us_router

    include_tushare_router(app, tushare_us_router)

    from routes.tushare_index_routes import router as tushare_index_router

    include_tushare_router(app, tushare_index_router)

    from routes.tushare_futopt_routes import (
        fut_router as tushare_fut_router,
        opt_router as tushare_opt_router,
    )

    include_tushare_router(app, tushare_fut_router)
    include_tushare_router(app, tushare_opt_router)

    from routes.tushare_rate_routes import router as tushare_rate_router

    include_tushare_router(app, tushare_rate_router)

    from routes.tushare_cbbond_routes import (
        cb_router as tushare_cb_router,
        bond_router as tushare_bond_router,
    )

    include_tushare_router(app, tushare_cb_router)
    include_tushare_router(app, tushare_bond_router)

    from routes.tushare_macro_routes import router as tushare_macro_router

    include_tushare_router(app, tushare_macro_router)

    from routes.tushare_factor_routes import router as tushare_factor_router

    include_tushare_router(app, tushare_factor_router)

    from routes.tushare_extended_routes import router as tushare_extended_router

    include_tushare_router(app, tushare_extended_router)

    _include_optional_router(
        app,
        "iwencai_macro_router",
        "routes.iwencai_macro_routes",
    )

    from routes.health_routes import router as health_router

    app.include_router(health_router)
    app.add_api_route("/", _root_status, methods=["GET"])

    from routes.flash_routes import router as flash_router

    app.include_router(flash_router)

    from aspd_routes import router as aspd_router

    app.include_router(aspd_router)

    _include_optional_router(app, "composite_router", "composite_routes")
    _include_optional_router(app, "product_analysis_router", "product_analysis.router")
    _include_optional_routers(
        app,
        "onepage_router",
        [
            ("onepage.routes", "router"),
            ("onepage.routes", "page_router"),
            ("onepage.interpret", "router"),
        ],
    )

    from composite_routes.us_temperature import router as us_temperature_router

    app.include_router(us_temperature_router)

    from data_mirror import mirror_router

    app.include_router(mirror_router)

    from us_backtest.routes import router as us_backtest_router

    app.include_router(us_backtest_router)
    return cron_available
