# -*- coding: utf-8 -*-
"""myfund 后端配置：全部从环境变量读取，不引入额外依赖。"""
import logging
import os
from pathlib import Path

logger = logging.getLogger("myfund.config")

SERVICE_DIR = Path(__file__).resolve().parent.parent


def _dotenv_disabled() -> bool:
    """脚本沙箱子进程等场景禁止回读服务目录 .env，避免打穿 env 白名单。"""
    return os.getenv("MYFUND_DISABLE_DOTENV", "").strip().lower() in {
        "1",
        "true",
        "yes",
        "on",
    }


def _load_env_file(path: Path) -> None:
    """把 KEY=VALUE 写入 os.environ（仅填充尚未设置的键）。

    使用调用方传入的绝对路径，不依赖进程 cwd。缺失文件视为无操作。
    已存在的环境变量（含空字符串）不被覆盖，便于 systemd / 测试注入。
    """
    if _dotenv_disabled():
        return
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return
    except OSError:
        return
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        if line.startswith("export "):
            line = line[7:].lstrip()
        key, _, value = line.partition("=")
        key = key.strip()
        if not key or key in os.environ:
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        os.environ[key] = value


# 无论从哪个 cwd 启动，都读 services/myfund/.env，避免 JWT_SECRET 退回默认值
# 导致旧 token 全部 401。
_load_env_file(SERVICE_DIR / ".env")

DISPLAY_TIMEZONE = os.getenv("MYFUND_DISPLAY_TIMEZONE", "Asia/Shanghai").strip() or (
    "Asia/Shanghai"
)


def _env_bool(name: str, default: bool = False) -> bool:
    val = os.getenv(name)
    if val is None or val.strip() == "":
        return default
    return val.strip().lower() in ("1", "true", "yes", "on")


# fin-data 上游基址（金融 API 全部由 fin-data 服务提供）
FIN_DATA_BASE_URL = os.getenv("FIN_DATA_BASE_URL", "http://127.0.0.1:8000").rstrip("/")

# 自建 job runner 数据目录（chat / spawn_job / spawn_coro_job）
MYFUND_JOB_DATA_DIR = Path(
    os.getenv("MYFUND_JOB_DATA_DIR", str(SERVICE_DIR / "data" / "jobs"))
)

# JWT（pyjwt，HS256，7 天）。默认空；启动时由 validate_runtime_config 拒绝已知弱密钥。
JWT_SECRET = os.getenv("JWT_SECRET", "") or ""
JWT_ALGORITHM = "HS256"
JWT_EXPIRE_DAYS = 7
_INSECURE_JWT_SECRETS = frozenset(
    {
        "",
        "myfund-dev-secret-change-me",
        "change-me-to-a-long-random-string",
    }
)
DEBUG = _env_bool("MYFUND_DEBUG", False)
ALLOW_DEV_SECRET = _env_bool("MYFUND_ALLOW_DEV_SECRET", False)
# 生产默认关闭用户名直接注册；测试/开发由 ALLOW_DEV_SECRET 或显式环境变量打开。
ALLOW_LEGACY_REGISTER = _env_bool(
    "MYFUND_ALLOW_LEGACY_REGISTER", True if ALLOW_DEV_SECRET else False
)
# model.api_key 与通知通道密钥字段的对称加密口令（AES-256-GCM，见 secret_store.py）；
# 生产未配置则拒绝启动。口令变更后旧密文不可解密，需在管理页重新填写。
KEY_ENC_KEY = (os.getenv("MYFUND_KEY_ENC_KEY") or "").strip()
# 普通对话门控的代码默认值。运行时由 chat_gate_config 按
# env/进程覆盖 > DB > 以下默认值合并；保留 CHAT_* 常量兼容进程参数与既有测试。
CHAT_MAX_CONCURRENT_JOBS_DEFAULT = 10
CHAT_MAX_ITER_DEFAULT = 100
CHAT_AGENT_TIMEOUT_SEC_DEFAULT = 600.0
CHAT_FINALIZATION_TIMEOUT_SEC_DEFAULT = 300.0
CHAT_TOOL_TIMEOUT_SEC_DEFAULT = 120.0
CHAT_RETRY_MAX_DEFAULT = 5
CHAT_TOOL_FAILURE_STREAK_LIMIT_DEFAULT = 5
CHAT_ORCHESTRATION_INPUT_BUDGET_TOKENS_DEFAULT = 512_000
CHAT_ORCHESTRATION_OUTPUT_BUDGET_TOKENS_DEFAULT = 48_000
CHAT_ORCHESTRATION_PLANNER_INPUT_RESERVE_TOKENS_DEFAULT = 8_000
CHAT_ORCHESTRATION_PLANNER_OUTPUT_RESERVE_TOKENS_DEFAULT = 2_048
CHAT_ORCHESTRATION_FINAL_INPUT_RESERVE_TOKENS_DEFAULT = 240_000
CHAT_ORCHESTRATION_FINAL_OUTPUT_RESERVE_TOKENS_DEFAULT = 24_000
CHAT_ORCHESTRATION_PLANNER_TIMEOUT_SEC_DEFAULT = 30.0
CHAT_ORCHESTRATION_CHILD_TIMEOUT_SOFT_SEC_DEFAULT = 120.0
CHAT_ORCHESTRATION_CHILD_TIMEOUT_HARD_SEC_DEFAULT = 150.0
CHAT_ORCHESTRATION_CHILD_MAX_ROUNDS_DEFAULT = 10
CHAT_ORCHESTRATION_REQUIRED_COVERAGE_THRESHOLD_DEFAULT = 1.0
CHAT_ORCHESTRATION_GUIDE_ACCOUNTABILITY_THRESHOLD_DEFAULT = 1.0
CHAT_ORCHESTRATION_REQUEST_COVERAGE_THRESHOLD_DEFAULT = 1.0
CHAT_HUMANIZER_ENABLED_DEFAULT = 1
CHAT_HUMANIZER_TIMEOUT_SEC_DEFAULT = 180.0
CHAT_HUMANIZER_MAX_OUTPUT_TOKENS_DEFAULT = 12_000

# 单用户同时 running 的 chat job 上限。
CHAT_MAX_CONCURRENT_JOBS = int(
    os.getenv(
        "MYFUND_CHAT_MAX_CONCURRENT_JOBS",
        str(CHAT_MAX_CONCURRENT_JOBS_DEFAULT),
    )
)
CHAT_MAX_ITER = int(os.getenv("MYFUND_CHAT_MAX_ITER", str(CHAT_MAX_ITER_DEFAULT)))
# 所有 attempt 共享主执行墙钟；收尾不预留、不抢占主预算，最多额外调用一次。
CHAT_AGENT_TIMEOUT_SEC = float(
    os.getenv("MYFUND_CHAT_AGENT_TIMEOUT_SEC", str(CHAT_AGENT_TIMEOUT_SEC_DEFAULT))
)
CHAT_FINALIZATION_TIMEOUT_SEC = float(
    os.getenv(
        "MYFUND_CHAT_FINALIZATION_TIMEOUT_SEC",
        str(CHAT_FINALIZATION_TIMEOUT_SEC_DEFAULT),
    )
)
# 普通/慢源/规划统一由 runtime 外层这一档覆盖；工具内部不再嵌套分层超时。
CHAT_TOOL_TIMEOUT_SEC = float(
    os.getenv("MYFUND_CHAT_TOOL_TIMEOUT_SEC", str(CHAT_TOOL_TIMEOUT_SEC_DEFAULT))
)
CHAT_TOOL_FAILURE_STREAK_LIMIT = int(
    os.getenv(
        "MYFUND_CHAT_TOOL_FAILURE_STREAK_LIMIT",
        str(CHAT_TOOL_FAILURE_STREAK_LIMIT_DEFAULT),
    )
)
CHAT_ORCHESTRATION_INPUT_BUDGET_TOKENS = int(
    os.getenv(
        "MYFUND_CHAT_ORCHESTRATION_INPUT_BUDGET_TOKENS",
        str(CHAT_ORCHESTRATION_INPUT_BUDGET_TOKENS_DEFAULT),
    )
)
CHAT_ORCHESTRATION_OUTPUT_BUDGET_TOKENS = int(
    os.getenv(
        "MYFUND_CHAT_ORCHESTRATION_OUTPUT_BUDGET_TOKENS",
        str(CHAT_ORCHESTRATION_OUTPUT_BUDGET_TOKENS_DEFAULT),
    )
)
CHAT_ORCHESTRATION_PLANNER_INPUT_RESERVE_TOKENS = int(
    os.getenv(
        "MYFUND_CHAT_ORCHESTRATION_PLANNER_INPUT_RESERVE_TOKENS",
        str(CHAT_ORCHESTRATION_PLANNER_INPUT_RESERVE_TOKENS_DEFAULT),
    )
)
CHAT_ORCHESTRATION_PLANNER_OUTPUT_RESERVE_TOKENS = int(
    os.getenv(
        "MYFUND_CHAT_ORCHESTRATION_PLANNER_OUTPUT_RESERVE_TOKENS",
        str(CHAT_ORCHESTRATION_PLANNER_OUTPUT_RESERVE_TOKENS_DEFAULT),
    )
)
CHAT_ORCHESTRATION_FINAL_INPUT_RESERVE_TOKENS = int(
    os.getenv(
        "MYFUND_CHAT_ORCHESTRATION_FINAL_INPUT_RESERVE_TOKENS",
        str(CHAT_ORCHESTRATION_FINAL_INPUT_RESERVE_TOKENS_DEFAULT),
    )
)
CHAT_ORCHESTRATION_FINAL_OUTPUT_RESERVE_TOKENS = int(
    os.getenv(
        "MYFUND_CHAT_ORCHESTRATION_FINAL_OUTPUT_RESERVE_TOKENS",
        str(CHAT_ORCHESTRATION_FINAL_OUTPUT_RESERVE_TOKENS_DEFAULT),
    )
)
CHAT_ORCHESTRATION_PLANNER_TIMEOUT_SEC = float(
    os.getenv(
        "MYFUND_CHAT_ORCHESTRATION_PLANNER_TIMEOUT_SEC",
        str(CHAT_ORCHESTRATION_PLANNER_TIMEOUT_SEC_DEFAULT),
    )
)
CHAT_ORCHESTRATION_CHILD_TIMEOUT_SOFT_SEC = float(
    os.getenv(
        "MYFUND_CHAT_ORCHESTRATION_CHILD_TIMEOUT_SOFT_SEC",
        str(CHAT_ORCHESTRATION_CHILD_TIMEOUT_SOFT_SEC_DEFAULT),
    )
)
CHAT_ORCHESTRATION_CHILD_TIMEOUT_HARD_SEC = float(
    os.getenv(
        "MYFUND_CHAT_ORCHESTRATION_CHILD_TIMEOUT_HARD_SEC",
        str(CHAT_ORCHESTRATION_CHILD_TIMEOUT_HARD_SEC_DEFAULT),
    )
)
CHAT_ORCHESTRATION_CHILD_MAX_ROUNDS = int(
    os.getenv(
        "MYFUND_CHAT_ORCHESTRATION_CHILD_MAX_ROUNDS",
        str(CHAT_ORCHESTRATION_CHILD_MAX_ROUNDS_DEFAULT),
    )
)
CHAT_ORCHESTRATION_REQUIRED_COVERAGE_THRESHOLD = float(
    os.getenv(
        "MYFUND_CHAT_ORCHESTRATION_REQUIRED_COVERAGE_THRESHOLD",
        str(CHAT_ORCHESTRATION_REQUIRED_COVERAGE_THRESHOLD_DEFAULT),
    )
)
CHAT_ORCHESTRATION_GUIDE_ACCOUNTABILITY_THRESHOLD = float(
    os.getenv(
        "MYFUND_CHAT_ORCHESTRATION_GUIDE_ACCOUNTABILITY_THRESHOLD",
        str(CHAT_ORCHESTRATION_GUIDE_ACCOUNTABILITY_THRESHOLD_DEFAULT),
    )
)
CHAT_ORCHESTRATION_REQUEST_COVERAGE_THRESHOLD = float(
    os.getenv(
        "MYFUND_CHAT_ORCHESTRATION_REQUEST_COVERAGE_THRESHOLD",
        str(CHAT_ORCHESTRATION_REQUEST_COVERAGE_THRESHOLD_DEFAULT),
    )
)
# chat 终稿去 AI 味：独立于主墙钟的单轮润色窗口；失败一律交付初稿。
CHAT_HUMANIZER_ENABLED = int(
    os.getenv("MYFUND_CHAT_HUMANIZER_ENABLED", str(CHAT_HUMANIZER_ENABLED_DEFAULT))
)
CHAT_HUMANIZER_TIMEOUT_SEC = float(
    os.getenv(
        "MYFUND_CHAT_HUMANIZER_TIMEOUT_SEC", str(CHAT_HUMANIZER_TIMEOUT_SEC_DEFAULT)
    )
)
CHAT_HUMANIZER_MAX_OUTPUT_TOKENS = int(
    os.getenv(
        "MYFUND_CHAT_HUMANIZER_MAX_OUTPUT_TOKENS",
        str(CHAT_HUMANIZER_MAX_OUTPUT_TOKENS_DEFAULT),
    )
)
# mybot-web 对外 origin。peer_bot 投递 pill 的 open_url 指向该站 /:id
# 对话页（真实路由，不发明工作台）。公开站是 invstbot.com；www 见 CORS。
MYBOT_WEB_PUBLIC_ORIGIN_DEFAULT = "https://invstbot.com"
MYBOT_PUBLIC_ORIGINS = (
    "https://invstbot.com",
    "https://www.invstbot.com",
)
MYBOT_WEB_PUBLIC_ORIGIN = (
    os.getenv("MYBOT_WEB_PUBLIC_ORIGIN") or MYBOT_WEB_PUBLIC_ORIGIN_DEFAULT
).rstrip("/")

DATA_PLATFORM_CLIENT_ID = os.getenv("DATA_PLATFORM_CLIENT_ID", "api-docs")
DATA_PLATFORM_CLIENT_SECRET = os.getenv("DATA_PLATFORM_CLIENT_SECRET", "")
DATA_PLATFORM_REDIRECT_URI = os.getenv("DATA_PLATFORM_REDIRECT_URI", "")

def invstbot_env(name: str, default: str | None = None) -> str | None:
    """Read ``INVSTBOT_<name>``, falling back to the legacy ``MYFUND_<name>``."""
    return os.getenv(f"INVSTBOT_{name}") or os.getenv(f"MYFUND_{name}") or default


# 对用户可见的产品名（通知标题、OAuth 客户端名等）。
BRAND_NAME = (os.getenv("INVSTBOT_BRAND_NAME") or "InvstBot").strip() or "InvstBot"

# CORS 读 INVSTBOT_CORS_ORIGINS（逗号分隔，兼容旧名 MYFUND_CORS_ORIGINS）。
# 未设置时只放行 invstbot.com。myfund 旧路由挂载时 main 还会并入
# MYFUND_PUBLIC_BASE_URL；本地 Vite 代理 /api 时浏览器是同源，不必再加 origin。
_MYBOT_CORS_ORIGINS_DEFAULT = ",".join(MYBOT_PUBLIC_ORIGINS)
CORS_ORIGINS = [
    x.strip()
    for x in (invstbot_env("CORS_ORIGINS") or _MYBOT_CORS_ORIGINS_DEFAULT).split(",")
    if x.strip()
]

# 对外访问基址（飞书 OAuth 回调 / 扫码授权 URL）。生产须公网 HTTPS。
MYFUND_PUBLIC_BASE_URL = (
    os.getenv("MYFUND_PUBLIC_BASE_URL")
    or os.getenv("APP_BASE_URL")
    or "http://127.0.0.1:80"
).rstrip("/")
APP_BASE_URL = MYFUND_PUBLIC_BASE_URL
APP_SECRET = os.getenv("APP_SECRET") or os.getenv("MYFUND_APP_SECRET") or JWT_SECRET

# 存储引擎：mysql（默认，生产）| sqlite（回滚 / 部分单测）
DB_ENGINE = (os.getenv("DB_ENGINE") or os.getenv("MYFUND_DB_ENGINE") or "mysql").strip().lower()
if DB_ENGINE not in {"mysql", "sqlite"}:
    DB_ENGINE = "mysql"

# SQLite 路径（DB_ENGINE=sqlite 时使用）
DB_PATH = os.getenv("DB_PATH", str(SERVICE_DIR / "data" / "myfund.db"))

# MySQL（凭据只从环境变量读取，禁止写入源码）
MYFUND_DB_HOST = (os.getenv("MYFUND_DB_HOST") or os.getenv("DB_HOST") or "127.0.0.1").strip()
try:
    MYFUND_DB_PORT = int(os.getenv("MYFUND_DB_PORT") or os.getenv("DB_PORT") or "3306")
except (TypeError, ValueError):
    MYFUND_DB_PORT = 3306
MYFUND_DB_USER = (os.getenv("MYFUND_DB_USER") or os.getenv("DB_USER") or "root").strip()
MYFUND_DB_PASSWORD = os.getenv("MYFUND_DB_PASSWORD") or os.getenv("DB_PASSWORD") or ""
# 不用 DB_NAME 回退，避免误连 fin-data 库
MYFUND_DB_NAME = (os.getenv("MYFUND_DB_NAME") or "myfund").strip() or "myfund"

# ---- 环境隔离硬闸（import 期即生效，覆盖 pytest/unittest/裸脚本全路径） ----
# 任何进程 import 本模块时：若 DB 目标是「远程主机 + 疑似生产库名」且未显式放行，
# 立即失败。生产由 systemd 注入 /etc/myfund-prod.env（含 MYFUND_ALLOW_PROD_DB_NAME=1），
# 测试由 run_tests.sh 注入 myfund_test*；两者都不会被误拦。
if DB_ENGINE == "mysql":
    _db_host = (os.getenv("MYFUND_DB_HOST") or os.getenv("DB_HOST") or "").strip().lower()
    _db_name = MYFUND_DB_NAME.lower()
    _is_test_name = "_test" in _db_name or _db_name.startswith("test_")
    _is_local_host = _db_host.startswith(("127.", "localhost", "::1"))
    _prod_like = _db_name in {"myfund", "fin-data", "fin_data"} or _db_name.endswith(
        ("_prod", "-prod", "_staging", "-staging")
    )
    _explicit_allow = os.getenv("MYFUND_ALLOW_PROD_DB_NAME") == "1"
    # 远程 + 非测试库名一律要显式放行（含 myfund_staging / myfund_prod）。
    # 本机 127.0.0.1 仍放行，避免单测默认库名 myfund 在 import 期炸掉。
    if not _is_test_name and not _explicit_allow and not _is_local_host:
        raise RuntimeError(
            f"拒绝启动：DB 目标 {MYFUND_DB_NAME!r}@{_db_host} 不是测试库且未放行。"
            "生产请设 MYFUND_ALLOW_PROD_DB_NAME=1；测试库名须含 _test / test_。"
        )

# 新用户注册赠送点数；无效配置回退为 2000。
try:
    MYFUND_SIGNUP_BONUS_POINTS = int(os.getenv("MYFUND_SIGNUP_BONUS_POINTS", "2000"))
except (TypeError, ValueError):
    MYFUND_SIGNUP_BONUS_POINTS = 2000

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
    "http://127.0.0.1:80/api/auth/oauth/google/callback",
)
GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"
GOOGLE_USERINFO_URL = "https://www.googleapis.com/oauth2/v2/userinfo"

# 产品系统邮件（注册 / 登录验证码 / 忘记密码）。
# Cloudflare Email Sending 优先，失败回退 Resend。两者都未配置则发信禁用。
def _env_stripped(name: str) -> str:
    return (os.getenv(name) or "").strip()


def _env_optional(*names: str) -> str | None:
    for name in names:
        value = _env_stripped(name)
        if value:
            return value
    return None


# 注册序列默认发件人。显示名是 InvstBot；地址本地部分仍是 welcome@，但不作为可见标题。
PRODUCT_MAIL_FROM_DEFAULT = "InvstBot <welcome@no-replay.invstbot.com>"
# 注册与登录邮箱验证码共用这一主题。重置密码、变更邮箱仍用各自文案。
REGISTER_EMAIL_SUBJECT = "【InvstBot】登录邮箱验证码"

_resend_raw = os.getenv("RESEND_API_KEY")
RESEND_API_KEY = (_resend_raw or "").strip() or None
RESEND_FROM = os.getenv("RESEND_FROM", PRODUCT_MAIL_FROM_DEFAULT)
RESEND_API_URL = os.getenv("RESEND_API_URL", "https://api.resend.com/emails")

# CF_* 为主名；同时接受 CLOUDFLARE_* 别名。发件地址可覆盖。
_CF_EMAIL_FROM_DEFAULT = PRODUCT_MAIL_FROM_DEFAULT
CF_EMAIL_API_TOKEN = _env_optional("CF_EMAIL_API_TOKEN", "CLOUDFLARE_EMAIL_API_TOKEN")
CF_ACCOUNT_ID = _env_optional("CF_ACCOUNT_ID", "CLOUDFLARE_ACCOUNT_ID")
CF_EMAIL_FROM = (
    _env_optional("CF_EMAIL_FROM", "CLOUDFLARE_EMAIL_FROM") or _CF_EMAIL_FROM_DEFAULT
)
# 空 / auto：凭据自动选择。cloudflare | resend 为显式指定。
MAIL_PROVIDER = _env_stripped("MAIL_PROVIDER").lower()


def cloudflare_email_configured() -> bool:
    """Cloudflare 发信三要素：token、account id、from。"""
    return bool(
        (CF_EMAIL_API_TOKEN or "").strip()
        and (CF_ACCOUNT_ID or "").strip()
        and (CF_EMAIL_FROM or "").strip()
    )


def resend_email_configured() -> bool:
    return bool((RESEND_API_KEY or "").strip())


def resolved_mail_provider() -> str | None:
    """返回 ``cloudflare``、``resend`` 或 ``None``（都不可用）。

    ``MAIL_PROVIDER=cloudflare|resend`` 显式指定。
    未设置时：Cloudflare 凭据齐全则 cloudflare，否则有 Resend key 则 resend。
    """
    explicit = (MAIL_PROVIDER or "").strip().lower()
    if explicit in {"cloudflare", "resend"}:
        return explicit
    if explicit not in {"", "auto"}:
        logger.warning("未知 MAIL_PROVIDER=%s，改为按凭据自动选择", explicit[:32])
    if cloudflare_email_configured():
        return "cloudflare"
    if resend_email_configured():
        return "resend"
    return None


def email_sender_configured() -> bool:
    """注册 / 登录 / 找回密码的发信门闩。

    Cloudflare 或 Resend 任一可用即视为已配置。
    ``MAIL_PROVIDER=resend`` 时只认 Resend。
    """
    provider = resolved_mail_provider()
    if provider == "resend":
        return resend_email_configured()
    if provider == "cloudflare":
        return cloudflare_email_configured() or resend_email_configured()
    return False


# 验证码有效期（秒）与邮箱发送限频
CAPTCHA_EXPIRE_SECONDS = int(os.getenv("MYFUND_CAPTCHA_EXPIRE_SECONDS", "300"))
EMAIL_CODE_EXPIRE_SECONDS = int(os.getenv("MYFUND_EMAIL_CODE_EXPIRE_SECONDS", "300"))
EMAIL_SEND_COOLDOWN_SECONDS = int(os.getenv("MYFUND_EMAIL_SEND_COOLDOWN_SECONDS", "60"))

# Chat provider 自恢复重试：包含 LLMError 400 协议错误；所有尝试共享主墙钟。
# 最多 CHAT_RETRY_MAX 次（含首次），指数退避基数 CHAT_RETRY_BASE_BACKOFF 秒（2s/4s/8s…）。
# 每次尝试/退避/原因均写入任务日志；全部失败则任务最终置 failed。
CHAT_RETRY_MAX = int(os.getenv("MYFUND_CHAT_RETRY_MAX", str(CHAT_RETRY_MAX_DEFAULT)))
CHAT_RETRY_BASE_BACKOFF = int(os.getenv("MYFUND_CHAT_RETRY_BASE_BACKOFF", "2"))

# 自动化调度循环（asyncio，无 APScheduler）。单测请设 MYFUND_SCHEDULER_ENABLED=0
# 以免 TestClient lifespan 扫到 enabled interval 任务并真调 LLM。
SCHEDULER_ENABLED = _env_bool("MYFUND_SCHEDULER_ENABLED", True)
SCHEDULER_INTERVAL_SEC = int(os.getenv("MYFUND_SCHEDULER_INTERVAL_SEC", "30"))

# 微信 iLink：全局 bot_token（单 bot 多用户）。
# 优先 MYFUND_WECHAT_BOT_TOKEN，其次 data/wechat-credentials.json。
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

# 通知路由与 outbox 重试。跨平台 fallback 默认关闭，避免把内容投递到用户
# 未指定的平台；旧部署可显式打开兼容开关。
NOTIFY_CHANNEL_PRIORITY_DEFAULT = ("wechat", "dingtalk", "feishu", "email", "qq")
NOTIFY_CHANNEL_PRIORITY = tuple(
    item.strip().lower()
    for item in os.getenv(
        "MYFUND_NOTIFY_CHANNEL_PRIORITY",
        ",".join(NOTIFY_CHANNEL_PRIORITY_DEFAULT),
    ).split(",")
    if item.strip()
)
NOTIFY_CROSS_CHANNEL_FALLBACK = _env_bool(
    "MYFUND_NOTIFY_CROSS_CHANNEL_FALLBACK", False
)
NOTIFY_MAX_ATTEMPTS = max(1, int(os.getenv("MYFUND_NOTIFY_MAX_ATTEMPTS", "3")))
NOTIFY_RETRY_BACKOFF_SEC = max(
    0.0, float(os.getenv("MYFUND_NOTIFY_RETRY_BACKOFF_SEC", "3"))
)
NOTIFY_RETRY_WORKER_INTERVAL_SEC = max(
    0.1, float(os.getenv("MYFUND_NOTIFY_RETRY_WORKER_INTERVAL_SEC", "1"))
)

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

# mybot L1 本地工具分流。默认开：日常（含未分类闲聊）留在 Bot，
# 明确专家活才走 ExpertCall。设 0 则回退 #106「每条消息都专家」。
MYBOT_LOCAL_ROUTING = _env_bool("MYFUND_MYBOT_LOCAL_ROUTING", True)

# Research rollout is independent from request-budget recovery. Empty Bot list
# enables all owned Bots; a nonempty list is a fail-closed staged allowlist.
MYBOT_RESEARCH_ENABLED = _env_bool("MYBOT_RESEARCH_ENABLED", True)
MYBOT_RESEARCH_BOT_IDS = os.getenv("MYBOT_RESEARCH_BOT_IDS", "").strip()

# Outbound context projections are independent of routing, billing and V2.
# None means window-scaled defaults; zero retains each documented disable meaning.
def _mybot_optional_int(name: str) -> int | None:
    value = os.getenv(name, "").strip()
    try:
        return int(value) if value else None
    except ValueError:
        return None


MYBOT_CTX_CLEAR = _env_bool("MYBOT_CTX_CLEAR", True)
MYBOT_CTX_CLEAR_TRIGGER_TOKENS = _mybot_optional_int("MYBOT_CTX_CLEAR_TRIGGER_TOKENS")
MYBOT_CTX_CLEAR_KEEP_TOOL_USES = _mybot_optional_int("MYBOT_CTX_CLEAR_KEEP_TOOL_USES")
MYBOT_CTX_CLEAR_AT_LEAST_CHARS = _mybot_optional_int("MYBOT_CTX_CLEAR_AT_LEAST_CHARS")
MYBOT_CTX_CLEAR_EXCLUDE = os.getenv("MYBOT_CTX_CLEAR_EXCLUDE", "")
MYBOT_CTX_COMPACT = _env_bool("MYBOT_CTX_COMPACT", True)
MYBOT_CTX_ADAPTIVE = _env_bool("MYBOT_CTX_ADAPTIVE", True)
MYBOT_CTX_OVERFLOW_RECOVERY = _env_bool("MYBOT_CTX_OVERFLOW_RECOVERY", True)
MYBOT_CTX_COMPACT_AT_TOKENS = _mybot_optional_int("MYBOT_CTX_COMPACT_AT_TOKENS")
MYBOT_CTX_COMPACT_RESERVE_TOKENS = _mybot_optional_int("MYBOT_CTX_COMPACT_RESERVE_TOKENS")
MYBOT_CTX_COMPACT_KEEP_RECENT_TOKENS = _mybot_optional_int("MYBOT_CTX_COMPACT_KEEP_RECENT_TOKENS")
MYBOT_CTX_COMPACT_INSTRUCTIONS = os.getenv("MYBOT_CTX_COMPACT_INSTRUCTIONS", "").strip()
MYBOT_CTX_LOOKAHEAD_TOKENS = _mybot_optional_int("MYBOT_CTX_LOOKAHEAD_TOKENS")
MYBOT_CTX_HISTORY_TOKENS = _mybot_optional_int("MYBOT_CTX_HISTORY_TOKENS")
MYBOT_CTX_COMPACT_MIN_GROWTH_TOKENS = _mybot_optional_int("MYBOT_CTX_COMPACT_MIN_GROWTH_TOKENS")
MYBOT_CTX_COMPACT_COOLDOWN_SECONDS = _mybot_optional_int("MYBOT_CTX_COMPACT_COOLDOWN_SECONDS")
MYBOT_CTX_COMPACT_MAX_ATTEMPTS = _mybot_optional_int("MYBOT_CTX_COMPACT_MAX_ATTEMPTS")
MYBOT_CTX_COMPACT_MAX_FAILURES = _mybot_optional_int("MYBOT_CTX_COMPACT_MAX_FAILURES")
MYBOT_CTX_COMPACT_MAX_MODEL_CALLS = _mybot_optional_int("MYBOT_CTX_COMPACT_MAX_MODEL_CALLS")
MYBOT_CTX_COMPACT_MAX_INPUT_TOKENS = _mybot_optional_int("MYBOT_CTX_COMPACT_MAX_INPUT_TOKENS")
MYBOT_CTX_COMPACT_MAX_OUTPUT_TOKENS = _mybot_optional_int("MYBOT_CTX_COMPACT_MAX_OUTPUT_TOKENS")
MYBOT_TOOL_RESULT_MAX_CHARS = max(0, int(os.getenv("MYBOT_TOOL_RESULT_MAX_CHARS", "32000")))
MYBOT_CHILD_RESULT_MAX_CHARS = max(0, int(os.getenv("MYBOT_CHILD_RESULT_MAX_CHARS", "8000")))
MYBOT_TOOL_RESULT_FILE_THRESHOLD_CHARS = max(0, int(os.getenv("MYBOT_TOOL_RESULT_FILE_THRESHOLD_CHARS", "2000")))

# Every MyBot run executes as a WorkTurn; the rollout flags
# MYBOT_WORK_TURN_ENABLED / MYBOT_WORK_TURN_BOT_IDS no longer exist.
MYBOT_WORK_TURN_ACTIVE_SECONDS = max(60, int(os.getenv("MYBOT_WORK_TURN_ACTIVE_SECONDS", "900")))
MYBOT_WORK_TURN_FINAL_SECONDS = max(15, int(os.getenv("MYBOT_WORK_TURN_FINAL_SECONDS", "90")))
MYBOT_WORK_TURN_INPUT_TOKENS = max(16000, int(os.getenv("MYBOT_WORK_TURN_INPUT_TOKENS", "512000")))
MYBOT_WORK_TURN_OUTPUT_TOKENS = max(4000, int(os.getenv("MYBOT_WORK_TURN_OUTPUT_TOKENS", "128000")))
MYBOT_WORK_TURN_MODEL_STEPS = max(8, int(os.getenv("MYBOT_WORK_TURN_MODEL_STEPS", "64")))
MYBOT_WORK_TURN_API_ATTEMPTS = max(8, int(os.getenv("MYBOT_WORK_TURN_API_ATTEMPTS", "96")))
MYBOT_WORK_TURN_TOOL_CALLS = max(8, int(os.getenv("MYBOT_WORK_TURN_TOOL_CALLS", "192")))
MYBOT_WORK_TURN_PARALLEL_READS = max(1, min(8, int(os.getenv("MYBOT_WORK_TURN_PARALLEL_READS", "4"))))
MYBOT_WORK_TURN_EXPIRES_SECONDS = max(60, int(os.getenv("MYBOT_WORK_TURN_EXPIRES_SECONDS", "86400")))

# 对话入口已降级 Jev（2026-10-28）：默认每一轮走 mybot agent
# （execute_local_turn）。不跑 embed / LLM shadow / CUTOVER，不自动
# ExpertCall，入口也不再调用 fulfill_price_alert_turn。
# 东京即使 MYBOT_DECISION_ROUTING / MYBOT_DECISION_CUTOVER=on 也不切流。
# 紧急回滚：MYBOT_JEV_DEMOTED=0（恢复下面这些开关的旧入口行为）。
# MYBOT_JEV_DEMOTED=1
# mybot Jev 式题库分流。默认 off。shadow 只写审计，live 仍走关键词。
# 仅 MYBOT_JEV_DEMOTED=0 时，对话入口才会读取本开关。
# on 已完整支持置信度门控 + 关键词回退，但部署可继续保持 shadow/off，
# 等显式切换时再打开。不要在本 PR 把 Tokyo / 生产改成 on。
# MYBOT_DECISION_ROUTING=off|shadow|on
# MYBOT_DECISION_TIMEOUT_SEC=2
# MYBOT_ROUTE_AUTO_ACCEPT=0
# P2a embedding shadow（默认 shadow：只写 answers_json.embed_shadow，不改 live）
# MYBOT_EMBED_SHADOW=shadow
# MYBOT_EMBED_ENCODER=hashed_char_ngram_v1
# MYBOT_EMBED_TOP_K=5
# MYBOT_EMBED_INDEX_SOURCES=route_example,question_bank
# P2b 灰区 LLM shadow（默认 shadow：只写 answers_json.llm_shadow，不改 live；
# on 亦当 shadow。不改 MYBOT_DECISION_ROUTING 语义。Tokyo 薄索引 <32 条会走 LLM。）
# MYBOT_LLM_SHADOW=shadow
# MYBOT_LLM_SHADOW_TIMEOUT_SEC=6
# MYBOT_LLM_SKIP_MIN_SCORE=0.72
# MYBOT_LLM_SKIP_MIN_INDEX=32
# P2c 校准切流（默认 off：live 仍 keyword / 既有 ROUTING 门控。Tokyo 勿默默打开。）
# 建议：先把 MYBOT_LLM_SHADOW_TIMEOUT_SEC 调到 5–8 并抽查 shadow 周报，再显式 CUTOVER=on。
# MYBOT_DECISION_CUTOVER=off
# MYBOT_CUTOVER_LLM_MIN_CONF=0.75
# HistoryPack：同一 user×bot 近窗事实 + H1 滚动摘要。不把规则焦点注入提示词。
# MYBOT_HISTORY_PACK 主开关，默认开（仅 mybot 面）。0/false/off 关闭近窗与摘要。
# MYBOT_HISTORY_SUMMARY 默认开（需 PACK 开）；0 则退回纯 H0 近窗。
# MYBOT_HISTORY_SUMMARY_LLM 默认开：异步润色摘要；失败用抽取折叠。不计费。
# MYBOT_HISTORY_FOCUS 仍控制焦点表的清空；默认开。成功轮不再把简称或回答 URL
# 刮成「当前焦点」写回提示词。0 则连清空也不做。
# 近窗 N=8，硬预算约 3000 字；摘要约 400–800 字，存在 mybot_history_summary。
# 「忘掉刚才 / 换个话题」清掉已存焦点行，不擦近窗或已存摘要。
# 历史 / 摘要 token 只写 answers_json.history_pack 审计，不计费。审计里的 focus 为空。
# 不改 DECISION_ROUTING / CUTOVER / progress_ack。不上 Hindsight / 向量库。
# MYBOT_HISTORY_PACK=1
# MYBOT_HISTORY_SUMMARY=1
# MYBOT_HISTORY_SUMMARY_LLM=1
# MYBOT_HISTORY_FOCUS=1
# Jev UX：ExpertCall / peer 派发与交付时发短进度气泡（LLM 按 bot 人设润色）。
# 默认开（便宜且失败降级模板，不挡 create/delivery）。0/false/off 关闭。
# 不改 DECISION_ROUTING / CUTOVER / compose_dispatch_brief / HistoryPack。
# MYBOT_PROGRESS_ACK=1
# MYBOT_PROGRESS_ACK_TIMEOUT_SEC=2.5

# SearXNG 聚合搜索（web_search 主路径；失败回退 DuckDuckGo lite）
SEARXNG_URL = os.getenv("SEARXNG_URL", "http://127.0.0.1:18080").rstrip("/")

# 上游 HTTP 超时（秒）
HTTP_TIMEOUT = float(os.getenv("MYFUND_HTTP_TIMEOUT", "5"))
HTTP_DOSSIER_TIMEOUT = float(os.getenv("MYFUND_HTTP_DOSSIER_TIMEOUT", "15"))
HTTP_STOCK_DOSSIER_TIMEOUT = float(os.getenv("MYFUND_HTTP_STOCK_DOSSIER_TIMEOUT", "25"))
HTTP_FALLBACK_TIMEOUT = float(os.getenv("MYFUND_HTTP_FALLBACK_TIMEOUT", "8"))
HTTP_FALLBACK_BUDGET = float(os.getenv("MYFUND_HTTP_FALLBACK_BUDGET", "30"))

# 自动化 Agent 全局预算。所有角色使用同一轮次/墙钟；单轮 LLM 超时仍取
# model.timeout_sec，runner 会在运行时保证墙钟不小于该值。
AUTOMATION_AGENT_TIMEOUT_SEC = float(
    os.getenv("MYFUND_AUTOMATION_AGENT_TIMEOUT_SEC", "600")
)
AUTOMATION_AGENT_MAX_ITER = int(
    os.getenv("MYFUND_AUTOMATION_AGENT_MAX_ITER", "100")
)
AUTOMATION_LLM_TIMEOUT_FALLBACK_SEC = float(
    os.getenv("MYFUND_AUTOMATION_LLM_TIMEOUT_FALLBACK_SEC", "300")
)
AUTOMATION_RETRY_ATTEMPTS = int(
    os.getenv("MYFUND_AUTOMATION_RETRY_ATTEMPTS", "3")
)
# 上下文按字符近似，不引入 tokenizer。input budget 已预留 output 空间，
# 最终硬上限还会受 CONTEXT_CHAR_LIMIT 约束。
AGENT_CONTEXT_CHAR_LIMIT = int(
    os.getenv("MYFUND_AGENT_CONTEXT_CHAR_LIMIT", "1000000")
)
AGENT_INPUT_BUDGET_CHARS = int(
    os.getenv("MYFUND_AGENT_INPUT_BUDGET_CHARS", "300000")
)
AGENT_OUTPUT_RESERVE_CHARS = int(
    os.getenv("MYFUND_AGENT_OUTPUT_RESERVE_CHARS", "64000")
)
# 旧环境变量只保留无行为兼容，自动化运行时不再读取角色专属轮次。
AUTOMATION_EXECUTOR_MAX_ITER = AUTOMATION_AGENT_MAX_ITER
AUTOMATION_TICK_CONCURRENCY = int(os.getenv("MYFUND_AUTOMATION_TICK_CONCURRENCY", "4"))
AUTOMATION_WATCH_CONCURRENCY = int(
    os.getenv("MYFUND_AUTOMATION_WATCH_CONCURRENCY", "4")
)
AUTOMATION_USER_CONCURRENCY = int(os.getenv("MYFUND_AUTOMATION_USER_CONCURRENCY", "2"))
AUTOMATION_BREAKER_FAILS = int(os.getenv("MYFUND_AUTOMATION_BREAKER_FAILS", "5"))
AUTOMATION_BREAKER_COOLDOWN_SEC = float(
    os.getenv("MYFUND_AUTOMATION_BREAKER_COOLDOWN_SEC", "120")
)
# 自动化 run 可观测 jsonl（每 run 一行）；不扩展 automation_run 表。
OBSERVABILITY_DIR = Path(
    os.getenv(
        "MYFUND_OBSERVABILITY_DIR",
        str(SERVICE_DIR / "data" / "observability"),
    )
)
NEWS_SOURCE_STALE_DAYS = max(
    1, int(os.getenv("MYFUND_NEWS_SOURCE_STALE_DAYS", "3"))
)


def validate_runtime_config() -> None:
    """启动门禁：拒绝空/已知默认 JWT；多 worker 拒绝（单进程假设）。

    本地开发可设 MYFUND_ALLOW_DEV_SECRET=1 跳过 JWT 检查。
    """
    if AUTOMATION_AGENT_MAX_ITER < 1:
        raise RuntimeError("AUTOMATION_AGENT_MAX_ITER 必须 >= 1")
    if AUTOMATION_AGENT_TIMEOUT_SEC < 1:
        raise RuntimeError("AUTOMATION_AGENT_TIMEOUT_SEC 必须 >= 1")
    if AUTOMATION_LLM_TIMEOUT_FALLBACK_SEC < 1:
        raise RuntimeError("AUTOMATION_LLM_TIMEOUT_FALLBACK_SEC 必须 >= 1")
    if AUTOMATION_RETRY_ATTEMPTS < 1:
        raise RuntimeError("AUTOMATION_RETRY_ATTEMPTS 必须 >= 1")
    if AGENT_CONTEXT_CHAR_LIMIT < 1 or AGENT_INPUT_BUDGET_CHARS < 1:
        raise RuntimeError("Agent context/input budget 必须为正数")
    if AGENT_OUTPUT_RESERVE_CHARS < 0:
        raise RuntimeError("AGENT_OUTPUT_RESERVE_CHARS 不能为负数")

    secret = (JWT_SECRET or "").strip()
    if secret in _INSECURE_JWT_SECRETS:
        if ALLOW_DEV_SECRET:
            logger.warning(
                "JWT_SECRET 为空或为已知默认值，已由 MYFUND_ALLOW_DEV_SECRET=1 跳过"
            )
        else:
            raise RuntimeError(
                "JWT_SECRET 未配置或仍为已知默认值。请设置环境变量 JWT_SECRET；"
                "本地开发可设 MYFUND_ALLOW_DEV_SECRET=1。"
            )
    workers_raw = (
        os.getenv("WEB_CONCURRENCY")
        or os.getenv("UVICORN_WORKERS")
        or os.getenv("WORKERS")
        or ""
    ).strip()
    try:
        workers = int(workers_raw) if workers_raw else 1
    except ValueError:
        workers = 1
    if workers > 1:
        raise RuntimeError(
            f"myfund 按单进程设计（job / 熔断 / 缓存），检测到 WORKERS={workers}。"
            "请使用 --workers 1。"
        )
    if not KEY_ENC_KEY:
        if ALLOW_DEV_SECRET:
            logger.warning(
                "未配置 MYFUND_KEY_ENC_KEY：model.api_key 与通知通道密钥明文落库"
                "（已由 MYFUND_ALLOW_DEV_SECRET=1 跳过）。"
            )
        else:
            raise RuntimeError(
                "未配置 MYFUND_KEY_ENC_KEY，拒绝在生产启动"
                "（model.api_key 与通知通道密钥需加密落库）。"
                "本地开发可设 MYFUND_ALLOW_DEV_SECRET=1。"
            )
    _validate_db_credentials()


def _validate_db_credentials() -> None:
    """启动门禁：MySQL 模式下拒绝「凭据缺失回退到猜测默认值」。

    凭据隔离要求：生产 DB 凭据必须显式提供（systemd EnvironmentFile=/etc/myfund-prod.env
    或测试注入），绝不回退到 127.0.0.1/root/myfund 这类猜测值——那会让裸跑 pytest
    等进程连到意外的库。SQLite 模式（显式 DB_ENGINE=sqlite，供测试/回滚）不受影响。
    """
    if DB_ENGINE != "mysql":
        return
    host = os.getenv("MYFUND_DB_HOST") or os.getenv("DB_HOST")
    user = os.getenv("MYFUND_DB_USER") or os.getenv("DB_USER")
    pwd = os.getenv("MYFUND_DB_PASSWORD") or os.getenv("DB_PASSWORD")
    name = os.getenv("MYFUND_DB_NAME")
    if not host or not user or not name:
        raise RuntimeError(
            "MySQL 模式下缺少 DB 凭据（MYFUND_DB_HOST/USER/NAME 未显式配置）。"
            "生产请通过 /etc/myfund-prod.env（systemd EnvironmentFile）注入；"
            "测试请走 ./run_tests.sh（自动注入本地测试库）。禁止回退到猜测默认值。"
        )
    # 生产库名黑名单：即使凭据配错，也拒绝以生产库名运行（双保险，与 init_db 守卫同规则）
    lname = (name or "").lower()
    is_test = "_test" in lname or lname.startswith("test_")
    host_s = (host or "").lower()
    local = host_s.startswith(("127.", "localhost", "::1"))
    prod_like = lname in {"myfund", "fin-data", "fin_data"} or lname.endswith(
        ("_prod", "-prod", "_staging", "-staging")
    )
    if not is_test and not os.getenv("MYFUND_ALLOW_PROD_DB_NAME"):
        if not local or (prod_like and not local):
            raise RuntimeError(
                f"检测到库名 {name!r}@{host} 不是测试库且未放行。"
                "确认请设 MYFUND_ALLOW_PROD_DB_NAME=1；测试库名须含 _test。"
            )
