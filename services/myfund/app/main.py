# -*- coding: utf-8 -*-
"""myfund 后端入口（FastAPI，端口 8010）。"""
from contextlib import asynccontextmanager

from fastapi import FastAPI

from . import config
from .auth import router as auth_router
from .auth import user_router
from .automation import router as automation_router
from .channels import router as channels_router
from .chat import router as chat_router
from .db import init_db
from .proxy import close_http_client
from .proxy import router as proxy_router
from .watchlist import router as watchlist_router


@asynccontextmanager
async def lifespan(_app: FastAPI):
    # 首次启动自动建表（幂等）；退出时关闭复用的 httpx 客户端
    init_db()
    yield
    await close_http_client()


app = FastAPI(
    title="myfund API",
    description="自选股 / 自选基金 + 诊断自动化 后端服务",
    version="0.1.0",
    lifespan=lifespan,
)


@app.get("/api/health")
def health():
    return {
        "status": "ok",
        "service": "myfund",
        "fin_data_base_url": config.FIN_DATA_BASE_URL,
        "agim_enabled": config.MYFUND_AGIM_ENABLED,
    }


app.include_router(auth_router, prefix="/api")
app.include_router(user_router, prefix="/api")
app.include_router(watchlist_router, prefix="/api")
app.include_router(automation_router)  # 路由内已含 /api/automations 前缀
app.include_router(channels_router)    # 路由内已含 /api/channels 前缀
app.include_router(proxy_router)  # 路由内已含 /api 前缀
app.include_router(chat_router)   # 路由内已含 /api 前缀
