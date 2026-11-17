#!/usr/bin/env python3
"""已退役：路由校准脚本。

``app.mybot_route_calibrate`` 与专家分流 / JEV / shadow / cutover 路径已随
专家链下线删除。本入口保留仅为避免旧运维文档或 cron 静默 ImportError；
调用即退出非零并打印说明。
"""
from __future__ import annotations

import sys


def main() -> int:
    print(
        "calibrate_route_model 已退役："
        "mybot_route_calibrate 与 MYBOT_DECISION_* / EMBED / LLM_SHADOW / CUTOVER "
        "运行时门控已删除，校准不再可用。",
        file=sys.stderr,
    )
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
