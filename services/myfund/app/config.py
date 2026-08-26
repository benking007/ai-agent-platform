# -*- coding: utf-8 -*-
"""myfund 后端配置：全部从环境变量读取，不引入额外依赖。"""
import os
from pathlib import Path

SERVICE_DIR = Path(__file__).resolve().parent.parent


def _env_bool(name: str, default: bool = False) -> bool:
    val = os.getenv(name)
    if val is None or val.strip() == "":
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


# fin-data 上游基址（金融 API 全部由 fin-data 服务提供）
FIN_DATA_BASE_URL = os.getenv("FIN_DATA_BASE_URL", "http://127.0.0.1:8000").rstrip("/")

# AGIM 诊断通道开关：MYFUND_AGIM_ENABLED=1 时 POST /api/chat 才真正后台执行
MYFUND_AGIM_ENABLED = _env_bool("MYFUND_AGIM_ENABLED", False)

# agim 安装目录与 bgjob wrapper（后台任务）
AGIM_HOME = os.getenv("AGIM_HOME", os.path.expanduser("~/.agim"))
BGJOB_SCRIPT = os.path.join(AGIM_HOME, "scripts", "bgjob")
BGJOB_DATA_DIR = os.path.join(AGIM_HOME, "bgjobs")

# JWT（pyjwt，HS256，7 天）
JWT_SECRET = os.getenv("JWT_SECRET", "myfund-dev-secret-change-me")
JWT_ALGORITHM = "HS256"
JWT_EXPIRE_DAYS = 7

# SQLite
DB_PATH = os.getenv("DB_PATH", str(SERVICE_DIR / "data" / "myfund.db"))

# Google OAuth（未配置时 Google 通道返回 501，第一期走用户名密码）
GOOGLE_CLIENT_ID = os.getenv("GOOGLE_CLIENT_ID", "")
GOOGLE_CLIENT_SECRET = os.getenv("GOOGLE_CLIENT_SECRET", "")
GOOGLE_REDIRECT_URI = os.getenv(
    "GOOGLE_REDIRECT_URI",
    "http://127.0.0.1:8010/api/auth/oauth/google/callback",
)
GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://www.googleapis.com/oauth2/v2/userinfo"

# M3-06 崩溃自恢复重试：bgjob 内层 agim 命令失败（退出码非 0）时自动重投，
# 最多 CHAT_RETRY_MAX 次（含首次），指数退避基数 CHAT_RETRY_BASE_BACKOFF 秒（2s/4s/8s…）。
# 每次尝试/退避/原因均写入 bgjob 任务日志；全部失败则任务最终置 failed。
CHAT_RETRY_MAX = int(os.getenv("MYFUND_CHAT_RETRY_MAX", "3"))
CHAT_RETRY_BASE_BACKOFF = int(os.getenv("MYFUND_CHAT_RETRY_BASE_BACKOFF", "2"))

# M3-07 熔断：连续失败 ≥ CHAT_BREAKER_THRESHOLD 次后，POST /api/chat 返回
# 503「服务暂不可用，请稍后再试」（不创建 job）；CHAT_BREAKER_COOLDOWN 秒冷却窗口内
# 持续拒绝；窗口内任一任务成功即重置失败计数（半开后首次成功即关闭熔断）。
CHAT_BREAKER_THRESHOLD = int(os.getenv("MYFUND_CHAT_BREAKER_THRESHOLD", "5"))
CHAT_BREAKER_COOLDOWN = int(os.getenv("MYFUND_CHAT_BREAKER_COOLDOWN", "60"))

# AGIM 诊断入口与 JS 运行时（集中配置，chat.py 不再自行读环境变量）
AGIM_CLI_ENTRY = os.getenv("AGIM_CLI_ENTRY", str(SERVICE_DIR / "scripts" / "agim_ask.mjs"))
AGIM_NODE = os.getenv("MYFUND_AGIM_NODE", "bun")

# 上游 HTTP 超时（秒）
HTTP_TIMEOUT = float(os.getenv("MYFUND_HTTP_TIMEOUT", "5"))
HTTP_DOSSIER_TIMEOUT = float(os.getenv("MYFUND_HTTP_DOSSIER_TIMEOUT", "15"))
HTTP_STOCK_DOSSIER_TIMEOUT = float(os.getenv("MYFUND_HTTP_STOCK_DOSSIER_TIMEOUT", "25"))
HTTP_FALLBACK_TIMEOUT = float(os.getenv("MYFUND_HTTP_FALLBACK_TIMEOUT", "8"))
HTTP_FALLBACK_BUDGET = float(os.getenv("MYFUND_HTTP_FALLBACK_BUDGET", "30"))
