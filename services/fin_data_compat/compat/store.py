"""Durable portal identities, one-time credentials, and shared admission accounting.

SQLite serializes writers for local development. MySQL locks the principal row
before validating a key or admitting a request, so rotation cannot reset quotas
and concurrent workers cannot overspend the account budget.
"""
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
import hashlib
import secrets
import sqlite3
import time
import uuid
from pathlib import Path
from zoneinfo import ZoneInfo

from .errors import APIError
from . import policies, telemetry

SHANGHAI = ZoneInfo("Asia/Shanghai")


def digest(value):
    return hashlib.sha256(value.encode()).hexdigest()


def iso(value):
    return datetime.fromtimestamp(value, timezone.utc).isoformat() if value is not None else None


def day_info(now):
    local = datetime.fromtimestamp(now, SHANGHAI)
    reset = datetime.combine(local.date() + timedelta(days=1), datetime.min.time(), SHANGHAI)
    return local.date().isoformat(), reset


SCHEMA = [
    """CREATE TABLE IF NOT EXISTS principals (
        id VARCHAR(64) PRIMARY KEY, issuer VARCHAR(255) NOT NULL, subject VARCHAR(255) NOT NULL,
        username VARCHAR(255) NOT NULL, display_name VARCHAR(255) NOT NULL, email VARCHAR(512) NOT NULL,
        enabled INTEGER NOT NULL DEFAULT 1, daily_limit INTEGER NOT NULL,
        rate_start DOUBLE NOT NULL DEFAULT 0, rate_count INTEGER NOT NULL DEFAULT 0,
        UNIQUE (issuer, subject))""",
    """CREATE TABLE IF NOT EXISTS api_keys (
        id VARCHAR(64) PRIMARY KEY, principal_id VARCHAR(64) NOT NULL, name VARCHAR(80) NOT NULL,
        secret_hash VARCHAR(64) NOT NULL, prefix VARCHAR(64) NOT NULL,
        created_at DOUBLE NOT NULL, last_used_at DOUBLE, expires_at DOUBLE, revoked_at DOUBLE,
        rate_start DOUBLE NOT NULL DEFAULT 0, rate_count INTEGER NOT NULL DEFAULT 0)""",
    """CREATE TABLE IF NOT EXISTS portal_sessions (
        token_hash VARCHAR(64) PRIMARY KEY, principal_id VARCHAR(64) NOT NULL,
        csrf_token VARCHAR(128) NOT NULL, expires_at DOUBLE NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS login_flows (
        browser_hash VARCHAR(64) PRIMARY KEY, state VARCHAR(128) NOT NULL,
        verifier VARCHAR(128) NOT NULL, return_to VARCHAR(255) NOT NULL,
        expires_at DOUBLE NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS api_requests (
        id VARCHAR(64) PRIMARY KEY, principal_id VARCHAR(64) NOT NULL, key_id VARCHAR(64) NOT NULL,
        operation_id VARCHAR(160) NOT NULL, request_day VARCHAR(10) NOT NULL,
        status VARCHAR(16) NOT NULL, created_at DOUBLE NOT NULL, expires_at DOUBLE NOT NULL,
        completed_at DOUBLE, http_status INTEGER)""",
]
INDEXES = {
    "ix_api_keys_principal": ("api_keys", "principal_id"),
    "ix_api_requests_usage": ("api_requests", "principal_id, request_day, status"),
    "ix_portal_sessions_expiry": ("portal_sessions", "expires_at"),
    "ix_login_flows_expiry": ("login_flows", "expires_at"),
}


def _mysql_sql(sql, bound):
    """`?` → `%s` outside quotes and comments; with bound params PyMySQL runs
    ``sql % args``, so every other `%` is doubled."""
    out = []
    i, n = 0, len(sql)
    while i < n:
        ch = sql[i]
        if ch in "'\"`":
            end = i + 1
            while end < n:
                if sql[end] == "\\" and ch != "`":
                    end += 2
                elif sql[end] != ch:
                    end += 1
                elif sql[end + 1:end + 2] == ch:
                    end += 2
                else:
                    end += 1
                    break
            end = min(end, n)
        elif sql.startswith("--", i) or ch == "#":
            end = sql.find("\n", i)
            end = n if end < 0 else end
        elif sql.startswith("/*", i):
            end = sql.find("*/", i + 2)
            end = n if end < 0 else end + 2
        else:
            out.append("%s" if ch == "?" else "%%" if ch == "%" and bound else ch)
            i += 1
            continue
        token = sql[i:end]
        out.append(token.replace("%", "%%") if bound else token)
        i = end
    return "".join(out)


class Connection:
    def __init__(self, raw, mysql=False):
        self.raw = raw
        self.mysql = mysql

    def execute(self, sql, params=()):
        cursor = self.raw.cursor()
        cursor.execute(_mysql_sql(sql, params is not None) if self.mysql else sql, params)
        return cursor


class Store:
    def __init__(self, settings):
        self.settings = settings
        self.mysql = settings.database_engine == "mysql"

    @contextmanager
    def transaction(self):
        if self.mysql:
            import pymysql
            raw = pymysql.connect(host=self.settings.mysql_host, port=self.settings.mysql_port,
                                  user=self.settings.mysql_user, password=self.settings.mysql_password,
                                  database=self.settings.database, charset="utf8mb4",
                                  cursorclass=pymysql.cursors.DictCursor, autocommit=False,
                                  connect_timeout=5, read_timeout=5, write_timeout=5)
            with raw.cursor() as cursor:
                cursor.execute("SET TRANSACTION ISOLATION LEVEL READ COMMITTED")
            raw.begin()
        else:
            raw = sqlite3.connect(self.settings.database, timeout=5)
            raw.row_factory = sqlite3.Row
            raw.execute("PRAGMA busy_timeout=5000")
            raw.execute("BEGIN IMMEDIATE")
        try:
            yield Connection(raw, self.mysql)
            raw.commit()
        except BaseException:
            raw.rollback()
            raise
        finally:
            raw.close()

    def initialize(self):
        if not self.mysql:
            Path(self.settings.database).parent.mkdir(parents=True, exist_ok=True)
        with self.transaction() as conn:
            for statement in SCHEMA:
                conn.execute(statement)
            for statement in policies.SCHEMA:
                conn.execute(statement)
            for statement in telemetry.DDL:
                conn.execute(statement)
            for name, (table, columns) in INDEXES.items():
                if self.mysql:
                    found = conn.execute("SELECT 1 FROM information_schema.statistics WHERE table_schema=? AND table_name=? AND index_name=?", (self.settings.database, table, name)).fetchone()
                    if not found:
                        conn.execute(f"CREATE INDEX {name} ON {table} ({columns})")
                else:
                    conn.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {table} ({columns})")
            name = "ix_request_outcomes_recorded"
            if self.mysql:
                if not conn.execute("SELECT 1 FROM information_schema.statistics WHERE table_schema=? AND table_name=? AND index_name=?",
                                    (self.settings.database, "request_outcomes", name)).fetchone():
                    conn.execute(f"CREATE INDEX {name} ON request_outcomes(recorded_at)")
            else:
                conn.execute(f"CREATE INDEX IF NOT EXISTS {name} ON request_outcomes(recorded_at)")

    def _principal(self, conn, principal_id):
        lock = " FOR UPDATE" if self.mysql else ""
        row = conn.execute("SELECT * FROM principals WHERE id=?" + lock, (principal_id,)).fetchone()
        if row is None or not row["enabled"]:
            raise APIError(403, 40301, "账号暂不可使用开放接口")
        return dict(row)

    def login_flow(self, return_to):
        now = time.time()
        browser, state, verifier = (secrets.token_urlsafe(32) for _ in range(3))
        with self.transaction() as conn:
            conn.execute("DELETE FROM login_flows WHERE expires_at<?", (now,))
            conn.execute("INSERT INTO login_flows(browser_hash,state,verifier,return_to,expires_at) VALUES(?,?,?,?,?)",
                         (digest(browser), state, verifier, return_to, now + 600))
        return browser, state, verifier

    def consume_flow(self, browser, state):
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM login_flows WHERE browser_hash=?", (digest(browser),)).fetchone()
            if row is None or row["expires_at"] <= time.time() or not secrets.compare_digest(row["state"], state):
                raise APIError(400, 40001, "登录链接已过期，请重新登录")
            deleted = conn.execute("DELETE FROM login_flows WHERE browser_hash=?", (digest(browser),))
            if deleted.rowcount != 1:
                raise APIError(400, 40001, "登录链接已使用")
            return dict(row)

    def create_session(self, identity):
        issuer, subject = identity.get("issuer"), identity.get("sub")
        if not isinstance(issuer, str) or not isinstance(subject, str) or not issuer or not subject or len(issuer) > 255 or len(subject) > 255:
            raise APIError(503, 50302, "登录服务返回的账号信息不可用")
        principal_id = digest(issuer + "\0" + subject)
        token, csrf = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        with self.transaction() as conn:
            insert = "INSERT IGNORE" if self.mysql else "INSERT OR IGNORE"
            conn.execute(insert + " INTO principals(id,issuer,subject,username,display_name,email,daily_limit) VALUES(?,?,?,?,?,?,?)",
                         (principal_id, issuer, subject, str(identity.get("username") or "")[:255],
                          str(identity.get("display_name") or identity.get("username") or "")[:255],
                          str(identity.get("email") or "")[:512], self.settings.daily_limit))
            self._principal(conn, principal_id)
            conn.execute("UPDATE principals SET username=?,display_name=?,email=? WHERE id=?",
                         (str(identity.get("username") or "")[:255], str(identity.get("display_name") or identity.get("username") or "")[:255],
                          str(identity.get("email") or "")[:512], principal_id))
            conn.execute("DELETE FROM portal_sessions WHERE expires_at<?", (time.time(),))
            conn.execute("INSERT INTO portal_sessions(token_hash,principal_id,csrf_token,expires_at) VALUES(?,?,?,?)",
                         (digest(token), principal_id, csrf, time.time() + self.settings.session_seconds))
        return token

    def session(self, token):
        if not token:
            raise APIError(401, 40101, "请先登录")
        with self.transaction() as conn:
            row = conn.execute("SELECT principal_id,csrf_token FROM portal_sessions WHERE token_hash=? AND expires_at>?",
                               (digest(token), time.time())).fetchone()
            if row is None:
                raise APIError(401, 40101, "请先登录")
            user = self._principal(conn, row["principal_id"])
            return {"user": {key: user[key] for key in ("id", "username", "display_name", "email")},
                    "csrf_token": row["csrf_token"]}

    def logout(self, token):
        with self.transaction() as conn:
            conn.execute("DELETE FROM portal_sessions WHERE token_hash=?", (digest(token),))

    @staticmethod
    def _key_info(row, now=None):
        now = now or time.time()
        status = "revoked" if row["revoked_at"] is not None else "expired" if row["expires_at"] is not None and row["expires_at"] <= now else "active"
        return {"id": row["id"], "name": row["name"], "prefix": row["prefix"], "status": status,
                **{key: iso(row[key]) for key in ("created_at", "last_used_at", "expires_at", "revoked_at")}}

    def list_keys(self, principal_id):
        with self.transaction() as conn:
            self._principal(conn, principal_id)
            return [self._key_info(row) for row in conn.execute("SELECT * FROM api_keys WHERE principal_id=? ORDER BY created_at DESC,id DESC LIMIT 100", (principal_id,)).fetchall()]

    def _new_key(self, conn, principal_id, name):
        active = conn.execute("SELECT COUNT(*) AS n FROM api_keys WHERE principal_id=? AND revoked_at IS NULL AND (expires_at IS NULL OR expires_at>?)", (principal_id, time.time())).fetchone()["n"]
        if active >= 10:
            raise APIError(400, 40001, "每个账号最多保留 10 个有效 Key")
        key_id = uuid.uuid4().hex
        raw = "ivk_" + key_id + "." + secrets.token_urlsafe(32)
        prefix = "ivk_" + key_id[:8]
        conn.execute("INSERT INTO api_keys(id,principal_id,name,secret_hash,prefix,created_at) VALUES(?,?,?,?,?,?)",
                     (key_id, principal_id, name, digest(raw), prefix, time.time()))
        row = conn.execute("SELECT * FROM api_keys WHERE id=?", (key_id,)).fetchone()
        return {"key": self._key_info(row), "api_key": raw}

    def create_key(self, principal_id, name):
        with self.transaction() as conn:
            self._principal(conn, principal_id)
            return self._new_key(conn, principal_id, name)

    def revoke_key(self, principal_id, key_id):
        with self.transaction() as conn:
            self._principal(conn, principal_id)
            row = conn.execute("SELECT id FROM api_keys WHERE id=? AND principal_id=?", (key_id, principal_id)).fetchone()
            if row is None:
                raise APIError(404, 40402, "Key 不存在")
            conn.execute("UPDATE api_keys SET revoked_at=COALESCE(revoked_at,?) WHERE id=?", (time.time(), key_id))

    def rotate_key(self, principal_id, key_id, grace_hours):
        with self.transaction() as conn:
            self._principal(conn, principal_id)
            old = conn.execute("SELECT * FROM api_keys WHERE id=? AND principal_id=?", (key_id, principal_id)).fetchone()
            if old is None or self._key_info(old)["status"] != "active":
                raise APIError(404, 40402, "有效 Key 不存在")
            expiry = time.time() + grace_hours * 3600
            if old["expires_at"] is not None:
                expiry = min(expiry, old["expires_at"])
            conn.execute("UPDATE api_keys SET expires_at=? WHERE id=?", (expiry, key_id))
            new = self._new_key(conn, principal_id, old["name"])
            scope = conn.execute("SELECT scopes_json FROM key_policies WHERE key_id=?",(key_id,)).fetchone()
            if scope:
                conn.execute("INSERT INTO key_policies(key_id,scopes_json) VALUES(?,?)",(new["key"]["id"],scope["scopes_json"]))
            return new

    @staticmethod
    def _expire(conn, principal_id, now):
        conn.execute("UPDATE api_requests SET status='failed',http_status=503,completed_at=? WHERE principal_id=? AND status='pending' AND expires_at<=?", (now, principal_id, now))

    def admit(self, raw, operation, *, reference_id=None, level=1, default_units=1, no_additional_charge=False):
        key_id = raw[4:].split(".", 1)[0] if raw.startswith("ivk_") else ""
        if len(raw) > 256 or len(key_id) != 32:
            raise APIError(401, 40101, "apiKey 无效或已失效")
        with self.transaction() as conn:
            key = conn.execute("SELECT * FROM api_keys WHERE id=?", (key_id,)).fetchone()
            if key is None or not secrets.compare_digest(key["secret_hash"], digest(raw)):
                raise APIError(401, 40101, "apiKey 无效或已失效")
            principal = self._principal(conn, key["principal_id"])
            key = conn.execute("SELECT * FROM api_keys WHERE id=?", (key_id,)).fetchone()
            # Waiting for the account lock may cross a rotation expiry or the
            # daily reset. Evaluate admission at the current locked state.
            now = time.time()
            if self._key_info(key, now)["status"] != "active":
                raise APIError(401, 40101, "apiKey 无效或已失效")
            self._expire(conn, principal["id"], now)
            for table, row in (("principals", principal), ("api_keys", key)):
                within = now - row["rate_start"] < 60
                count = row["rate_count"] if within else 0
                if count >= self.settings.requests_per_minute:
                    retry = max(1, int(61 - (now - row["rate_start"])))
                    raise APIError(429, 42901, "请求过于频繁，请稍后重试", headers={"Retry-After": str(retry)})
            day, reset = day_info(now)
            units = policies.admission(conn,principal,key,day,reference_id or operation,level,default_units,
                                       no_additional_charge=no_additional_charge)
            counts = conn.execute("SELECT status,COUNT(*) AS n FROM api_requests WHERE principal_id=? AND request_day=? GROUP BY status", (principal["id"], day)).fetchall()
            used = {row["status"]: row["n"] for row in counts}
            if used.get("succeeded", 0) + used.get("pending", 0) >= principal["daily_limit"]:
                raise APIError(429, 42902, "今日调用额度已用完", headers={"Retry-After": str(max(1, int(reset.timestamp() - now)))})
            if used.get("pending", 0) >= self.settings.max_inflight:
                raise APIError(429, 42901, "同时进行的请求过多", headers={"Retry-After": "2"})
            for table, row in (("principals", principal), ("api_keys", key)):
                within = now - row["rate_start"] < 60
                conn.execute(f"UPDATE {table} SET rate_start=?,rate_count=? WHERE id=?", (row["rate_start"] if within else now, row["rate_count"] + 1 if within else 1, row["id"]))
            rid = uuid.uuid4().hex
            conn.execute("UPDATE api_keys SET last_used_at=? WHERE id=?", (now, key_id))
            conn.execute("INSERT INTO api_requests(id,principal_id,key_id,operation_id,request_day,status,created_at,expires_at) VALUES(?,?,?,?,?,'pending',?,?)",
                         (rid, principal["id"], key_id, operation, day, now, now + self.settings.upstream_timeout * 3 + 30))
            conn.execute("INSERT INTO request_costs(request_id,units,reference_id) VALUES(?,?,?)",
                         (rid,units,reference_id or operation))
            return rid

    def finalize(self, rid, status, *, outcome=None):
        with self.transaction() as conn:
            changed = conn.execute("UPDATE api_requests SET status=?,http_status=?,completed_at=? WHERE id=? AND status='pending'",
                         ("succeeded" if status == 200 else "failed", status, time.time(), rid))
            if outcome and changed.rowcount == 1:
                telemetry.record(conn, reservation_id=rid, status=status, **outcome)

    def record_outcome(self, status, **outcome):
        with self.transaction() as conn:
            telemetry.record(conn, reservation_id=None, status=status, **outcome)

    def metrics(self):
        with self.transaction() as conn:
            return telemetry.prometheus([dict(row) for row in conn.execute("SELECT * FROM request_metrics").fetchall()])

    def diagnostic(self, trace_id):
        with self.transaction() as conn:
            row = conn.execute("SELECT * FROM request_outcomes WHERE trace_id=?", (trace_id,)).fetchone()
            return dict(row) if row else None

    def readiness(self):
        """Validate explicit migrations, not merely that the DB accepts TCP."""
        with self.transaction() as conn:
            for table in ("principals", "api_keys", "api_requests", "request_costs", "request_outcomes", "request_metrics"):
                conn.execute(f"SELECT 1 FROM {table} LIMIT 1").fetchone()
        return True

    def diagnostics_target(self):
        s = self.settings
        if self.mysql:
            return {"engine": "mysql", "database": s.database, "host": f"{s.mysql_host}:{s.mysql_port}", "table": "request_outcomes"}
        return {"engine": "sqlite", "database": s.database, "table": "request_outcomes"}

    def prune_diagnostics(self, days=30, dry_run=False):
        """Delete raw traces older than `days`; refuse to run against a missing or unmigrated database."""
        if not 7 <= days <= 365:
            raise ValueError("diagnostic retention must be 7..365 days")
        # sqlite3.connect would silently create an empty file and "prune" nothing.
        if not self.mysql and not Path(self.settings.database).is_file():
            raise RuntimeError(f"SQLite database {self.settings.database} does not exist; "
                               "configure COMPAT_DB_ENGINE/COMPAT_DB_NAME or run scripts/manage.py migrate")
        try:
            self.readiness()
        except Exception as exc:
            raise RuntimeError(f"platform schema is not ready in {self.settings.database}: {exc}") from exc
        cutoff = time.time() - days * 86400
        with self.transaction() as conn:
            total = conn.execute("SELECT COUNT(*) AS n FROM request_outcomes").fetchone()["n"]
            expired = conn.execute("SELECT COUNT(*) AS n FROM request_outcomes WHERE recorded_at<?", (cutoff,)).fetchone()["n"]
            deleted = 0
            if not dry_run:
                # Cumulative metric buckets remain intact after raw traces expire.
                deleted = conn.execute("DELETE FROM request_outcomes WHERE recorded_at<?", (cutoff,)).rowcount
        return {**self.diagnostics_target(), "days": days, "cutoff": iso(cutoff), "rows": total,
                "expired": expired, "deleted": deleted, "dry_run": dry_run}

    def usage(self, principal_id):
        now = time.time()
        day, reset = day_info(now)
        first = (datetime.fromtimestamp(now, SHANGHAI).date() - timedelta(days=6)).isoformat()
        with self.transaction() as conn:
            principal = self._principal(conn, principal_id)
            self._expire(conn, principal_id, now)
            rows = conn.execute("SELECT request_day,status,COUNT(*) AS n FROM api_requests WHERE principal_id=? AND request_day>=? GROUP BY request_day,status", (principal_id, first)).fetchall()
            by_day = {}
            for row in rows:
                by_day.setdefault(row["request_day"], {})[row["status"]] = row["n"]
            current = by_day.get(day, {})
            days = []
            for offset in range(7):
                date = (datetime.fromisoformat(first).date() + timedelta(days=offset)).isoformat()
                counts = by_day.get(date, {})
                days.append({"date": date, "successful": counts.get("succeeded", 0), "failed": counts.get("failed", 0), "total": sum(counts.values())})
            operations = conn.execute("SELECT operation_id,status,COUNT(*) AS n FROM api_requests WHERE principal_id=? AND request_day>=? GROUP BY operation_id,status", (principal_id, first)).fetchall()
            grouped = {}
            for row in operations:
                values = grouped.setdefault(row["operation_id"], {"operationId": row["operation_id"], "successful": 0, "failed": 0, "total": 0})
                values["total"] += row["n"]
                if row["status"] in {"succeeded", "failed"}:
                    values["successful" if row["status"] == "succeeded" else "failed"] += row["n"]
            used, reserved = current.get("succeeded", 0), current.get("pending", 0)
            return {"daily_limit": principal["daily_limit"], "used": used, "reserved": reserved,
                    "remaining": max(0, principal["daily_limit"] - used - reserved), "reset_at": reset.isoformat(),
                    "timezone": "Asia/Shanghai", "days": days, "operations": list(grouped.values()),
                    "entitlement":policies.usage(conn,principal,day)}
