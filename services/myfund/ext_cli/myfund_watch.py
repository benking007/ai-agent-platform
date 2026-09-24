#!/usr/bin/env python3
"""兼容壳：盯盘宝 CLI 的权威实现位于 ``skills/myfund-watch/scripts/myfund_watch.py``。

保留本路径只为本地调试习惯（``python3 ext_cli/myfund_watch.py list``）；
这里不做实现复制，避免两份代码漂移。导入本模块不会执行 CLI，
作为脚本运行时才转发到权威实现的 ``main()``。
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

TARGET = (
    Path(__file__).resolve().parent.parent
    / "skills"
    / "myfund-watch"
    / "scripts"
    / "myfund_watch.py"
)

if not TARGET.is_file():
    sys.stderr.write(f"未找到盯盘宝 CLI 实现：{TARGET}\n")
    raise SystemExit(1)

_spec = importlib.util.spec_from_file_location("myfund_watch_impl", TARGET)
_impl = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = _impl
_spec.loader.exec_module(_impl)

# 转发权威实现的公开名字，便于调试时按原方式调用（如 cli.main([...])）。
globals().update(
    {key: value for key, value in vars(_impl).items() if not key.startswith("__")}
)
main = _impl.main

if __name__ == "__main__":
    raise SystemExit(main())
