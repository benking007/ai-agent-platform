"""PoC：单进程同时承载 dashboard + fin-data router。

仅用于阶段 0a-5 验证：证明 fin-data 的 router 可以 in-process include
到 dashboard 的 FastAPI app 上。完成验证后删除即可。

启动后绑定 :8002（避开生产 :8000/:8001）。
"""
import os, sys, pathlib

ROOT = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "services" / "fin_data"))
sys.path.insert(0, str(ROOT / "apps" / "dashboard"))

# 测试用：覆盖 dashboard token 文件位置，避免污染 ~/.system-dashboard
os.environ["DASHBOARD_TOKEN_FILE"] = str(ROOT / ".verify-token")

# 1. 拉起 dashboard 的 app（含全部 dashboard router 与 auth middleware）
import server as dashboard_server
app = dashboard_server.app

# 2. 把 fin-data 现有 router 全部 include
from api_routes import router as fd_sources
from strategy_routes import router as fd_strategies
from paper_trade_routes import router as fd_paper_trade
from sentiment_routes import router as fd_sentiment
from kline_routes import router as fd_kline
from industry_leaders.routes import router as fd_leaders

# B-2..B-5 抽出来的 router（PR #4 合并后到位）
from health_routes import router as fd_health
from flash_routes import router as fd_flash
from realtime_routes import router as fd_realtime
from cron_routes import build_router as _build_cron_router

# cron build_router 返回 (router, available)。同进程模式下 cron_store/
# scheduler 在 query_api 装载时会 import 成功，available=True；失败则
# 退回 stub。这里我们只关心路由是否能挂上，不调度 scheduler 本体。
fd_cron, _cron_available = _build_cron_router()

# 注意：index_routes 会注册 / 与 /static —— dashboard 自己已有这两个
# 入口，所以同进程 mount 时跳过 index_routes，让 dashboard 接管前端。
# query_api 那边的 // /static 只在 fin-data 独立跑时才使用。

for r in (fd_sources, fd_strategies, fd_paper_trade, fd_sentiment,
          fd_kline, fd_leaders, fd_health, fd_flash, fd_realtime, fd_cron):
    app.include_router(r)

# 3. 列出当前所有路由（debug 用）
@app.get("/_unified/routes")
def _list_routes():
    return [
        {"path": r.path, "methods": sorted(r.methods)}
        for r in app.routes if hasattr(r, "methods")
    ]

if __name__ == "__main__":
    import uvicorn
    print(f"DASHBOARD_TOKEN: {dashboard_server.DASHBOARD_TOKEN}")
    uvicorn.run(app, host="127.0.0.1", port=8002, log_level="warning")
