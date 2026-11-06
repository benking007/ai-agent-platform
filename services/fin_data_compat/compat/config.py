"""Operator-owned configuration. No account or upstream state is read on import."""
from dataclasses import dataclass
import os
from urllib.parse import urlsplit


@dataclass(frozen=True)
class Settings:
    database: str = "data/platform.sqlite3"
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
        engine = os.getenv("COMPAT_DB_ENGINE", "sqlite")
        return cls(
            database=os.getenv("COMPAT_DB_NAME", "data/platform.sqlite3"),
            database_engine=engine,
            mysql_host=os.getenv("COMPAT_DB_HOST", "127.0.0.1"),
            mysql_port=int(os.getenv("COMPAT_DB_PORT", "3306")),
            mysql_user=os.getenv("COMPAT_DB_USER", ""),
            mysql_password=os.getenv("COMPAT_DB_PASSWORD", ""),
            auto_migrate=os.getenv("COMPAT_AUTO_MIGRATE", "1" if engine == "sqlite" else "0") == "1",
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
