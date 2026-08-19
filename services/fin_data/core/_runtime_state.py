"""运行期状态共享 — 只放跨模块需要的可变状态，避免循环 import。

历史上 _startup_status 定义在 query_api.py 的 if HAS_FASTAPI 块内的局部
作用域里，由 startup hook 写、health 端点读。当 health 端点抽出为独立
router 后，两端不再处于同一作用域，需要一个进程级共享的容器。

刻意不用 class —— 这只是一个 dict 容器，没有方法逻辑。
"""

# fin-data 启动状态：startup hook 在 query_api 中写，/health 端点读
startup_status: dict = {
    "ok": False,
    "errors": [],
    "started_at": None,
}
