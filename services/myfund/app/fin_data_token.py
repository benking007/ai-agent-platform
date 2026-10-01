"""读取 fin-data 访问令牌，供同步和代理注入。只读，不创建 token 文件。"""

from __future__ import annotations

import os
from pathlib import Path

_HEADER_NAME = "X-Fin-Data-Token"


def fin_data_token() -> str:
    """与 dashboard 同一套：环境变量优先，否则读 ``FIN_DATA_TOKEN_FILE`` 或 ``~/.fin-data/token``。"""
    token = os.getenv("FIN_DATA_TOKEN", "").strip().strip("'\"")
    if token:
        return token
    path = Path(
        os.getenv("FIN_DATA_TOKEN_FILE", os.path.expanduser("~/.fin-data/token"))
    )
    try:
        if path.is_file():
            return path.read_text(encoding="utf-8").strip()
    except OSError:
        return ""
    return ""


def fin_data_headers() -> dict[str, str]:
    token = fin_data_token()
    if not token:
        return {}
    return {_HEADER_NAME: token}
