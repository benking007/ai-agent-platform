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

# 对外访问基址（飞书 OAuth 回调 / 扫码授权 URL）。生产须公网 HTTPS。
MYFUND_PUBLIC_BASE_URL = (
    os.getenv("MYFUND_PUBLIC_BASE_URL")
    or os.getenv("APP_BASE_URL")
    or "http://127.0.0.1:8010"
).rstrip("/")
APP_BASE_URL = MYFUND_PUBLIC_BASE_URL
APP_SECRET = os.getenv("APP_SECRET") or os.getenv("MYFUND_APP_SECRET") or JWT_SECRET

# SQLite
DB_PATH = os.getenv("DB_PATH", str(SERVICE_DIR / "data" / "myfund.db"))

# 对话附件（uuid 文件名，目录自动创建；不进 git）
UPLOAD_DIR = Path(os.getenv("MYFUND_UPLOAD_DIR", str(SERVICE_DIR / "data" / "uploads")))
UPLOAD_MAX_BYTES = int(os.getenv("MYFUND_UPLOAD_MAX_BYTES", str(20 * 1024 * 1024)))

# 任务脚本包根：{TASKS_ROOT}/{task_id}/task.json + scripts/
# 可用 MYFUND_TASKS_ROOT 覆盖；默认 services/myfund/data/tasks
def tasks_root() -> Path:
    return Path(os.getenv("MYFUND_TASKS_ROOT", str(SERVICE_DIR / "data" / "tasks")))


TASKS_ROOT = Path(os.getenv("MYFUND_TASKS_ROOT", str(SERVICE_DIR / "data" / "tasks")))
TASK_SCRIPTS_TEMPLATE_DIR = SERVICE_DIR / "templates" / "task_scripts"

# 每用户产物根：{ARTIFACTS_ROOT}/{user_id}/artifacts/
# 自动化/报告文档经 POST /api/artifacts 落盘；首次访问自动建目录。不进 git（data/）。
ARTIFACTS_ROOT = Path(
    os.getenv("MYFUND_ARTIFACTS_ROOT", str(SERVICE_DIR / "data" / "workspaces"))
)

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

# AGIM 诊断入口与 JS 运行时（集中配置，chat.py / automation_runner 共用）
AGIM_CLI_ENTRY = os.getenv("AGIM_CLI_ENTRY", str(SERVICE_DIR / "scripts" / "agim_ask.mjs"))
AGIM_NODE = os.getenv("MYFUND_AGIM_NODE", "bun")

# 自动化调度循环（asyncio，无 APScheduler）。单测请设 MYFUND_SCHEDULER_ENABLED=0
# 以免 TestClient lifespan 扫到 enabled interval 任务并真调 agim。
SCHEDULER_ENABLED = _env_bool("MYFUND_SCHEDULER_ENABLED", True)
SCHEDULER_INTERVAL_SEC = int(os.getenv("MYFUND_SCHEDULER_INTERVAL_SEC", "30"))

# 微信 iLink：全局 bot_token（单 bot 多用户）。优先环境变量，其次 ~/.agim/wechat-credentials.json
MYFUND_WECHAT_BOT_TOKEN = os.getenv("MYFUND_WECHAT_BOT_TOKEN", "").strip()
MYFUND_ILINK_BASE_URL = os.getenv(
    "MYFUND_ILINK_BASE_URL", "https://ilinkai.weixin.qq.com"
).rstrip("/")
# 后台 getUpdates 轮询。未显式设置时：MYFUND_SCHEDULER_ENABLED=0（单测惯例）则关闭。
MYFUND_WECHAT_POLL_ENABLED = _env_bool("MYFUND_WECHAT_POLL_ENABLED", True)

# QQ 官方机器人（q.qq.com 个人实名入驻）。通道 config 优先，环境变量作占位/回退。
MYFUND_QQ_APP_ID = os.getenv("MYFUND_QQ_APP_ID", "").strip()
MYFUND_QQ_CLIENT_SECRET = os.getenv("MYFUND_QQ_CLIENT_SECRET", "").strip()
MYFUND_QQ_GROUP_OPENID = os.getenv("MYFUND_QQ_GROUP_OPENID", "").strip()

# 投资问询输入门禁（chat.py 层）。密码/密钥/验证码与 rm/删掉 从严；
# 文件/脚本类另见 CHAT_GATE_FILE_RE。命中一律 400。
CHAT_GATE_STRICT_RE = (
    r"密码|密钥|验证码|\bsecret\b|\btoken\b|命令行|删掉|\brm\s|sudo|退钱|转帐|转账"
)
CHAT_GATE_FILE_RE = (
    r"修改.{0,16}(配置|文件)|配置文件|执行.{0,24}(脚本|命令|python|bash|shell)"
    r"|python\s*脚本|写(入|到).{0,10}文件"
)
CHAT_GATE_DENIED = "该请求不在投资问询范围内，已拦截"

# 对话式提案：chat 解析到 {"proposal":...} 后落库 pending_approval
PROPOSAL_ENABLED = _env_bool("MYFUND_PROPOSAL_ENABLED", True)

# 上游 HTTP 超时（秒）
HTTP_TIMEOUT = float(os.getenv("MYFUND_HTTP_TIMEOUT", "5"))
HTTP_DOSSIER_TIMEOUT = float(os.getenv("MYFUND_HTTP_DOSSIER_TIMEOUT", "15"))
HTTP_STOCK_DOSSIER_TIMEOUT = float(os.getenv("MYFUND_HTTP_STOCK_DOSSIER_TIMEOUT", "25"))
HTTP_FALLBACK_TIMEOUT = float(os.getenv("MYFUND_HTTP_FALLBACK_TIMEOUT", "8"))
HTTP_FALLBACK_BUDGET = float(os.getenv("MYFUND_HTTP_FALLBACK_BUDGET", "30"))
