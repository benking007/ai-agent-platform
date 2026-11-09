"""Operator-owned configuration. No account or upstream state is read on import."""
from dataclasses import dataclass
import os
from pathlib import Path
from urllib.parse import urlsplit

SERVICE_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SQLITE_PATH = str(SERVICE_ROOT / "data" / "platform.sqlite3")


def shared_db_type():
    """The fin-data wide DB_TYPE/DB_BACKEND switch, lower-cased ('' when unset)."""
    return (os.getenv("DB_TYPE") or os.getenv("DB_BACKEND") or "").strip().lower()


def sqlite_path(value):
    """Relative SQLite paths resolve against the service root, never the process CWD."""
    path = Path(value).expanduser()
    return str(path if path.is_absolute() else SERVICE_ROOT / path)


@dataclass(frozen=True)
class Settings:
    database: str = DEFAULT_SQLITE_PATH
    mysql_host: str = "127.0.0.1"
    mysql_port: int = 3306
    mysql_user: str = ""
    mysql_password: str = ""
    database_engine: str = "sqlite"
    auto_migrate: bool = True
    public_origin: str = "http://127.0.0.1:8020"
    sso_origin: str = "http://127.0.0.1:5174"
    sso_api_origin: str = "http://127.0.0.1:8010"
    client_id: str = "api-docs"
    client_secret: str = ""
    findata_url: str = "http://127.0.0.1:8000"
    findata_token: str = ""
    ifund_url: str = "http://127.0.0.1:8003"
    ifund_pat: str = ""
    chart_url: str = "http://127.0.0.1:8021"
    chart_token: str = ""
    daily_limit: int = 1000
    requests_per_minute: int = 60
    session_seconds: int = 28800
    upstream_timeout: float = 8.0
    max_inflight: int = 16
    web_dist: str = ""
    cors_origins: tuple[str, ...] = ()
    ops_token: str = ""
    runtime_status_file: str = ""

    def __post_init__(self):
        if self.database_engine not in {"sqlite", "mysql"}:
            raise ValueError("COMPAT_DB_ENGINE must be sqlite or mysql")
        for value in (self.public_origin, self.sso_origin, self.sso_api_origin,
                      self.findata_url, self.ifund_url, self.chart_url):
            parts = urlsplit(value)
            if parts.scheme not in {"http", "https"} or not parts.hostname or parts.username or parts.password or parts.query or parts.fragment:
                raise ValueError("Configured origins must be HTTP(S) URLs without credentials or query")
        for origin in self.allowed_cors_origins:
            parts = urlsplit(origin)
            if (parts.scheme not in {"http", "https"} or not parts.hostname
                    or parts.username or parts.password or parts.query or parts.fragment
                    or parts.path not in {"", "/"} or "*" in origin):
                raise ValueError("CORS requires explicit HTTP(S) origins")
        if min(self.daily_limit, self.requests_per_minute, self.session_seconds, self.max_inflight) <= 0:
            raise ValueError("Limits must be positive")
        if self.upstream_timeout <= 0 or self.upstream_timeout > 60:
            raise ValueError("Upstream timeout must be within 0..60 seconds")
        if self.client_secret and len(self.client_secret) < 32:
            raise ValueError("DATA_PLATFORM_CLIENT_SECRET must contain at least 32 characters")
        if self.ops_token and len(self.ops_token) < 32:
            raise ValueError("COMPAT_OPS_TOKEN must contain at least 32 characters")
        public = urlsplit(self.public_origin)
        if public.scheme == "http" and public.hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("The public portal requires HTTPS outside localhost")
        if self.database_engine == "mysql" and self.auto_migrate:
            raise ValueError("MySQL requires explicit schema migration")
        if self.database_engine == "mysql" and (not self.database or any(c in self.database for c in "/\\.")):
            raise ValueError("COMPAT_DB_NAME must name the platform MySQL database (e.g. financial_open_platform), not a file path")

    @property
    def allowed_cors_origins(self):
        return tuple(dict.fromkeys(origin.rstrip("/") for origin in
                                   (self.cors_origins or (self.public_origin, self.sso_origin))))

    @property
    def secure_cookie(self):
        return urlsplit(self.public_origin).scheme == "https"

    @property
    def redirect_uri(self):
        return self.public_origin.rstrip("/") + "/console-api/callback"

    @classmethod
    def from_env(cls):
        engine = os.getenv("COMPAT_DB_ENGINE", "").strip().lower()
        shared = shared_db_type()
        if not engine:
            if shared == "mysql":
                raise ValueError(
                    "DB_TYPE/DB_BACKEND=mysql but COMPAT_DB_ENGINE is unset; refusing to fall back to SQLite. "
                    "Set COMPAT_DB_ENGINE=mysql with COMPAT_DB_NAME/HOST/PORT/USER/PASSWORD, "
                    "or COMPAT_DB_ENGINE=sqlite to opt in to a local SQLite file")
            engine = "sqlite"
        if engine == "mysql":
            database = os.getenv("COMPAT_DB_NAME", "").strip()
            if not database:
                raise ValueError("COMPAT_DB_ENGINE=mysql requires COMPAT_DB_NAME (e.g. financial_open_platform)")
        else:
            database = sqlite_path(os.getenv("COMPAT_DB_NAME") or DEFAULT_SQLITE_PATH)
        migrate_default = "1" if engine == "sqlite" and shared != "mysql" else "0"
        return cls(
            database=database,
            database_engine=engine,
            mysql_host=os.getenv("COMPAT_DB_HOST", "127.0.0.1"),
            mysql_port=int(os.getenv("COMPAT_DB_PORT", "3306")),
            mysql_user=os.getenv("COMPAT_DB_USER", ""),
            mysql_password=os.getenv("COMPAT_DB_PASSWORD", ""),
            auto_migrate=os.getenv("COMPAT_AUTO_MIGRATE", migrate_default) == "1",
            public_origin=os.getenv("COMPAT_PUBLIC_ORIGIN", "http://127.0.0.1:8020"),
            sso_origin=os.getenv("COMPAT_SSO_ORIGIN", "http://127.0.0.1:5174"),
            sso_api_origin=os.getenv("COMPAT_SSO_API_ORIGIN", "http://127.0.0.1:8010"),
            client_id=os.getenv("DATA_PLATFORM_CLIENT_ID", "api-docs"),
            client_secret=os.getenv("DATA_PLATFORM_CLIENT_SECRET", ""),
            findata_url=os.getenv("COMPAT_FINDATA_URL", "http://127.0.0.1:8000"),
            findata_token=os.getenv("COMPAT_FINDATA_TOKEN", ""),
            ifund_url=os.getenv("COMPAT_IFUND_URL", "http://127.0.0.1:8003"),
            ifund_pat=os.getenv("COMPAT_IFUND_PAT", ""),
            chart_url=os.getenv("COMPAT_CHART_URL","http://127.0.0.1:8021"),
            chart_token=os.getenv("COMPAT_CHART_TOKEN",""),
            daily_limit=int(os.getenv("COMPAT_DAILY_LIMIT", "1000")),
            requests_per_minute=int(os.getenv("COMPAT_REQUESTS_PER_MINUTE", "60")),
            upstream_timeout=float(os.getenv("COMPAT_UPSTREAM_TIMEOUT", "8")),
            max_inflight=int(os.getenv("COMPAT_MAX_INFLIGHT", "16")),
            web_dist=os.getenv("COMPAT_WEB_DIST", ""),
            ops_token=os.getenv("COMPAT_OPS_TOKEN", ""),
            runtime_status_file=os.getenv("COMPAT_RUNTIME_STATUS_FILE", ""),
            cors_origins=tuple(origin.strip() for origin in os.getenv("COMPAT_CORS_ORIGINS", "").split(",") if origin.strip()),
        )
