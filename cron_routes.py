#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
定时任务管理 — 管理密码 helper。

历史：本文件原本同时定义了一个 `router = APIRouter(prefix="/api/v1/cron")`
+ 一整套 `@router.*` CRUD 装饰器。但 query_api.py 实际改成在
`_register_cron_routes()` 内联注册（避免 router 挂载导致 404 的某历史 bug），
**那个 router 从未被 app.include_router 调用**，是 ~110 行死代码。删除以
免维护者误改它以为生效。

保留的：`require_admin_password` 依赖与 `ADMIN_PASSWORD_ENV` 常量 ——
query_api 的内联 cron 路由仍 `from cron_routes import require_admin_password`。
"""

import hmac
import os
from typing import Optional

from fastapi import Header, HTTPException

ADMIN_PASSWORD_ENV = "FIN_DATA_ADMIN_PASSWORD"


def require_admin_password(
    x_admin_password: Optional[str] = Header(
        default=None,
        alias="X-Admin-Password",
        description="管理密码，对应环境变量 FIN_DATA_ADMIN_PASSWORD",
    ),
) -> bool:
    """
    管理密码校验：用于所有定时任务的写操作与日志查看。

    - 环境变量 FIN_DATA_ADMIN_PASSWORD 未配置 → 503，避免"默认放开"。
    - 请求头 X-Admin-Password 缺失或为空 → 401。
    - 对比使用 hmac.compare_digest，防止时序攻击。

    Note: 在 phase-1 token middleware 之上再多一层管理密码 —— 任何穿透
    token 鉴权（拥有 token 即可调任意 /api/）的客户端，对 cron 写仍需要
    第二个秘密。这是有意为之的纵深防御。
    """
    expected = os.getenv(ADMIN_PASSWORD_ENV) or ""
    if not expected:
        raise HTTPException(
            status_code=503,
            detail=(
                "服务端未配置管理密码（请在环境变量 "
                f"{ADMIN_PASSWORD_ENV} 中设置，服务重启后生效）"
            ),
        )
    provided = x_admin_password or ""
    if not hmac.compare_digest(expected.encode("utf-8"), provided.encode("utf-8")):
        raise HTTPException(status_code=401, detail="管理密码错误")
    return True
