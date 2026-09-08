#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""东方财富公开接口配置。

``ut`` 是东财公开接口的客户端标识，不是用户凭据。集中放置并允许环境
变量覆盖，避免数据源模块各自硬编码，token 轮换时无需修改业务代码。
"""

from __future__ import annotations

import os

DEFAULT_EM_UT_TOKEN = "fa5fd1943c7b386f172d6893dbfba10b"
EM_UT_TOKEN_ENV = "FIN_DATA_EM_UT_TOKEN"


def eastmoney_ut_token() -> str:
    """返回东财公开接口 token；空环境变量按未配置处理。"""

    return (os.getenv(EM_UT_TOKEN_ENV) or "").strip() or DEFAULT_EM_UT_TOKEN
