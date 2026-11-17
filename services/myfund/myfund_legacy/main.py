"""myfund 旧站入口：InvstBot 后端 + myfund 专属路由与盯盘宝引擎。

与 invstbot-api 连同一个库时二者只能运行其一（见 services/invstbot/deploy.sh cutover/rollback）。
"""

from fastapi import APIRouter

from app import config
from app.chat import router as chat_router
from app.holdings import router as holdings_router
from app.main import build_app
from app.service_role import register_control_component
from app.strategy_platform import router as strategy_platform_router
from app.templates import router as templates_router
from invstbot_api.harness.bootstrap import install

from .ext_pick import router as ext_pick_router
from .ext_router import router as ext_router
from .ext_watch import router as ext_watch_router
from .ext_watch_engine import engine_enabled, run_engine
from .factors_files import router as factors_files_router
from .fund_strategy_admin import router as fund_strategy_admin_router
from .index_files import router as index_files_router
from .knowledge_routes import router as knowledge_router

MYFUND_ROUTES: tuple[tuple[APIRouter, str], ...] = (
    (ext_router, ""),
    (ext_watch_router, ""),
    (ext_pick_router, ""),
    (holdings_router, "/api"),
    (fund_strategy_admin_router, ""),
    (factors_files_router, ""),
    (strategy_platform_router, ""),
    (chat_router, ""),
    (templates_router, ""),
    (index_files_router, ""),
    (knowledge_router, ""),
)

if engine_enabled():
    register_control_component("myfund-ext-watch", run_engine)

install()
app = build_app(
    extra_routes=MYFUND_ROUTES,
    extra_cors_origins=(config.MYFUND_PUBLIC_BASE_URL,),
)

from invstbot_api.readiness import install_readiness  # noqa: E402

install_readiness(app)
