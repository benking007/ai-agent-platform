# -*- coding: utf-8 -*-
"""ifund 只读连接。

默认连与 fin-data 同一 MySQL 实例上的 ``ifund`` 库（复用 ``DB_HOST`` /
``DB_PORT`` / ``DB_USER`` / ``DB_PASSWORD``，库名默认 ``ifund``）。
显式 ``IFUND_DB_BACKEND=sqlite`` 或 sqlite/file URI 才回退到遗留 SQLite。
MySQL 连接或查询失败时抛 ``IfundDbError``，不会改去打开 SQLite。

SQL 仍用 ``?`` 占位。MySQL 执行前把字面 ``%`` 转成 ``%%``、再把 ``?`` 转成 ``%s``，
避免 ``LIKE '%ETF%'`` 被 PyMySQL 当成格式化符。
"""

from __future__ import annotations

import os
import sqlite3
import threading
import time
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import unquote, urlparse

BJ_TZ = timezone(timedelta(hours=8))
DEFAULT_STALE_LAG_DAYS = 8
DEFAULT_SQLITE_PATH = "/root/workspace/ifund/backend/data.db"
_FRESH_TTL_SECONDS = 60.0

_FRESH_LOCK = threading.Lock()
_FRESH_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}

_PROBES: tuple[tuple[str, str], ...] = (
    # ifund.fund_nav 没有 nav_date。MySQL 与 schema_sqlite.sql 都是 trade_date。
    ("fund_nav.trade_date", "SELECT MAX(trade_date) AS d FROM fund_nav"),
    ("fund_details.trade_date", "SELECT MAX(trade_date) AS d FROM fund_details"),
    ("fund_details.fetch_time", "SELECT MAX(fetch_time) AS d FROM fund_details"),
)
_PROBE_ORDER = [name for name, _ in _PROBES]


@dataclass(frozen=True)
class IfundConfig:
    backend: str  # mysql | sqlite
    locator: str  # 不含密码，可写进 payload
    host: str = ""
    port: int = 3306
    user: str = ""
    password: str = ""
    database: str = ""
    charset: str = "utf8mb4"
    path: str = ""

    @property
    def data_source(self) -> str:
        return "ifund_mysql" if self.backend == "mysql" else "ifund_sqlite"

    @property
    def source_token(self) -> str:
        return "ifund_mysql_ro" if self.backend == "mysql" else "ifund_sqlite_ro"


def reference_today() -> date:
    return datetime.now(BJ_TZ).date()


def reference_trading_day(today: date | None = None) -> date:
    """最近一个周一至周五。只跳过周末，不含交易所节假日。"""
    day = today or reference_today()
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


def stale_lag_days() -> int:
    raw = (os.getenv("IFUND_STALE_LAG_DAYS") or "").strip()
    if not raw:
        return DEFAULT_STALE_LAG_DAYS
    try:
        n = int(raw)
    except ValueError:
        return DEFAULT_STALE_LAG_DAYS
    return n if n >= 0 else DEFAULT_STALE_LAG_DAYS


def parse_as_of(value: Any) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    if len(text) >= 10 and text[4] == "-" and text[7] == "-":
        try:
            return date.fromisoformat(text[:10])
        except ValueError:
            return None
    digits = text.replace("-", "").replace("/", "").replace(" ", "")
    if len(digits) >= 8 and digits[:8].isdigit():
        try:
            return date(int(digits[:4]), int(digits[4:6]), int(digits[6:8]))
        except ValueError:
            return None
    return None


def _mysql_locator(user: str, host: str, port: int, database: str) -> str:
    who = user or "?"
    return f"mysql://{who}@{host}:{port}/{database}"


def _parse_uri(uri: str) -> IfundConfig:
    raw = uri.strip()
    if raw.lower().startswith("file:"):
        parsed = urlparse(raw)
        path = unquote(parsed.path or "")
        if not path:
            path = raw[5:].split("?", 1)[0]
        return IfundConfig(backend="sqlite", path=path, locator=f"sqlite://{path}")
    parsed = urlparse(raw)
    scheme = (parsed.scheme or "").lower()
    if scheme == "sqlite":
        path = unquote(parsed.path or "")
        if raw.startswith("sqlite:////") and path and not path.startswith("//"):
            pass
        return IfundConfig(backend="sqlite", path=path, locator=f"sqlite://{path}")
    if scheme in {"mysql", "mysql+pymysql"}:
        database = unquote((parsed.path or "").lstrip("/"))
        if not database:
            raise ValueError("IFUND_DB_URI 缺少库名")
        host = parsed.hostname or "127.0.0.1"
        port = parsed.port or 3306
        user = unquote(parsed.username or "")
        password = unquote(parsed.password or "")
        return IfundConfig(
            backend="mysql",
            locator=_mysql_locator(user, host, port, database),
            host=host,
            port=port,
            user=user,
            password=password,
            database=database,
        )
    raise ValueError("IFUND_DB_URI 只支持 mysql://、mysql+pymysql://、sqlite:// 或 file:")


def _db_defaults() -> tuple[str, int, str, str, str]:
    """复用 fin-data 的 MySQL 账号。库名单独取 ifund，不跟 DB_NAME。"""
    try:
        from core.db_config import DB_CHARSET, DB_HOST, DB_PASSWORD, DB_PORT, DB_USER
    except Exception:  # noqa: BLE001 - 配置模块失败时仍给出可覆盖的默认值
        return "127.0.0.1", 3306, "", "", "utf8mb4"
    return DB_HOST, int(DB_PORT), DB_USER, DB_PASSWORD, DB_CHARSET


def resolve_ifund_config() -> IfundConfig:
    uri = (os.getenv("IFUND_DB_URI") or "").strip()
    if uri:
        return _parse_uri(uri)
    backend = (os.getenv("IFUND_DB_BACKEND") or "mysql").strip().lower()
    if backend in {"sqlite", "sqlite3"}:
        path = (os.getenv("IFUND_DB_PATH") or DEFAULT_SQLITE_PATH).strip()
        return IfundConfig(backend="sqlite", path=path, locator=f"sqlite://{path}")
    if backend not in {"mysql", ""}:
        raise ValueError(f"IFUND_DB_BACKEND={backend!r} 无法识别，只支持 mysql 或 sqlite")
    host_d, port_d, user_d, password_d, charset_d = _db_defaults()
    host = (os.getenv("IFUND_DB_HOST") or host_d or "127.0.0.1").strip()
    port_raw = (os.getenv("IFUND_DB_PORT") or "").strip()
    port = int(port_raw) if port_raw else int(port_d or 3306)
    user = (os.getenv("IFUND_DB_USER") or user_d or "").strip()
    password = os.getenv("IFUND_DB_PASSWORD")
    if password is None:
        password = password_d or ""
    database = (os.getenv("IFUND_DB_NAME") or "ifund").strip() or "ifund"
    charset = (os.getenv("IFUND_DB_CHARSET") or charset_d or "utf8mb4").strip()
    return IfundConfig(
        backend="mysql",
        locator=_mysql_locator(user, host, port, database),
        host=host,
        port=port,
        user=user,
        password=password,
        database=database,
        charset=charset,
    )


class IfundDbError(RuntimeError):
    """ifund 库读取失败。调用方不得因此改连 SQLite。"""


def adapt_mysql_sql(sql: str) -> str:
    """有 ``?`` 时才转写。无占位符的 ``LIKE '%ETF%'`` 原样交给 MySQL。"""
    if "?" not in sql:
        return sql
    out: list[str] = []
    for ch in sql:
        if ch == "%":
            out.append("%%")
        elif ch == "?":
            out.append("%s")
        else:
            out.append(ch)
    return "".join(out)


class _Row(dict):
    def __getitem__(self, key: Any) -> Any:
        if isinstance(key, int):
            try:
                col = list(self.keys())[key]
            except IndexError as exc:
                raise IndexError(f"row index {key} out of range") from exc
            return dict.__getitem__(self, col)
        return dict.__getitem__(self, key)


class _MysqlCursor:
    def __init__(self, cur: Any) -> None:
        self._cur = cur

    def _wrap(self, row: Any) -> Any:
        if row is None:
            return None
        if isinstance(row, dict):
            return _Row(row)
        return row

    def fetchone(self) -> Any:
        return self._wrap(self._cur.fetchone())

    def fetchall(self) -> list[Any]:
        return [self._wrap(row) for row in self._cur.fetchall()]

    def close(self) -> None:
        self._cur.close()


class IfundConnection:
    def __init__(self, raw: Any, config: IfundConfig) -> None:
        self._raw = raw
        self.config = config
        self.backend = config.backend
        self.locator = config.locator

    def execute(self, sql: str, params: Any = None) -> Any:
        if self.backend == "mysql":
            adapted = adapt_mysql_sql(sql)
            cur = self._raw.cursor()
            if params is None:
                cur.execute(adapted)
            else:
                cur.execute(adapted, params)
            return _MysqlCursor(cur)
        if params is None:
            return self._raw.execute(sql)
        return self._raw.execute(sql, params)

    def close(self) -> None:
        self._raw.close()


def connect_sqlite(path: str, *, timeout: float = 5.0) -> IfundConnection:
    uri = f"file:{path}?mode=ro"
    raw = sqlite3.connect(uri, uri=True, timeout=timeout)
    raw.row_factory = sqlite3.Row
    raw.execute("PRAGMA query_only=ON")
    cfg = IfundConfig(backend="sqlite", path=path, locator=f"sqlite://{path}")
    return IfundConnection(raw, cfg)


def _connect_mysql(cfg: IfundConfig, *, timeout: float = 5.0) -> IfundConnection:
    """只连 MySQL。失败抛 IfundDbError，不打开 SQLite。"""
    try:
        import pymysql
        import pymysql.cursors

        raw = pymysql.connect(
            host=cfg.host,
            port=int(cfg.port),
            user=cfg.user,
            password=cfg.password,
            database=cfg.database,
            charset=cfg.charset or "utf8mb4",
            cursorclass=pymysql.cursors.DictCursor,
            autocommit=True,
            connect_timeout=max(1, int(timeout)),
            read_timeout=120,
            write_timeout=5,
            init_command="SET SESSION TRANSACTION READ ONLY",
        )
    except IfundDbError:
        raise
    except Exception as exc:
        raise IfundDbError(
            f"ifund MySQL 连接失败（{cfg.locator}），未回退 SQLite："
            f"{type(exc).__name__}: {exc}"
        ) from exc
    return IfundConnection(raw, cfg)


def connect_ifund(sqlite_path: str | None = None, *, timeout: float = 5.0) -> IfundConnection:
    if sqlite_path:
        return connect_sqlite(sqlite_path, timeout=timeout)
    cfg = resolve_ifund_config()
    if cfg.backend == "sqlite":
        return connect_sqlite(cfg.path, timeout=timeout)
    return _connect_mysql(cfg, timeout=timeout)


def is_ifund_db_error(exc: BaseException) -> bool:
    if isinstance(exc, (IfundDbError, sqlite3.Error)):
        return True
    name = type(exc).__module__
    return name.startswith("pymysql")


def ifund_read_failure(exc: BaseException) -> dict[str, Any]:
    """MySQL/SQLite 读取失败的端点 payload。不探测其他数据源。"""
    try:
        cfg = resolve_ifund_config()
    except Exception:  # noqa: BLE001
        cfg = None
    detail = f"{type(exc).__name__}: {exc}"
    if cfg is not None and cfg.backend == "sqlite":
        alert = f"ifund SQLite 读取失败，未改用其他数据源：{detail}"
        source = cfg.source_token
        data_source = cfg.data_source
        backend = cfg.backend
        locator = cfg.locator
    else:
        alert = f"ifund MySQL 读取失败，结果未写入快照，未回退 SQLite：{detail}"
        source = cfg.source_token if cfg else "ifund_mysql_ro"
        data_source = cfg.data_source if cfg else "ifund_mysql"
        backend = cfg.backend if cfg else "mysql"
        locator = cfg.locator if cfg else None
    return {
        "success": False,
        "fetch_time": datetime.now(BJ_TZ).strftime("%Y-%m-%d %H:%M:%S+08:00"),
        "source": source,
        "data_source": data_source,
        "data_backend": backend,
        "data_locator": locator,
        "data_as_of": None,
        "data_as_of_field": None,
        "data_as_of_detail": {},
        "reference_trading_day": reference_trading_day().isoformat(),
        "lag_days": None,
        "stale": True,
        "stale_threshold_days": stale_lag_days(),
        "freshness_calendar": "weekdays_only",
        "freshness_status": "unavailable",
        "freshness_alert": alert,
        "note": alert,
        "error": type(exc).__name__,
    }


def _cell(row: Any) -> Any:
    if row is None:
        return None
    try:
        return row["d"]
    except Exception:  # noqa: BLE001
        pass
    try:
        return row[0]
    except Exception:  # noqa: BLE001
        return None


def read_as_of_markers(conn: IfundConnection) -> dict[str, date | None]:
    found: dict[str, date | None] = {}
    for field, sql in _PROBES:
        try:
            row = conn.execute(sql).fetchone()
        except Exception:  # noqa: BLE001 - 缺表/缺列时换下一个探针
            found[field] = None
            continue
        found[field] = parse_as_of(_cell(row))
    return found


def assess_freshness(
    markers: dict[str, date | None],
    config: IfundConfig,
    *,
    today: date | None = None,
    threshold_days: int | None = None,
) -> dict[str, Any]:
    """用各表最新日期里最早的一天作为数据截至，避免某一张新表盖住旧表。"""
    threshold = DEFAULT_STALE_LAG_DAYS if threshold_days is None else threshold_days
    ref = reference_trading_day(today or reference_today())
    detail = {
        field: (markers.get(field).isoformat() if markers.get(field) else None)
        for field in _PROBE_ORDER
    }
    present = [(field, markers[field]) for field in _PROBE_ORDER if markers.get(field)]
    base = {
        "data_source": config.data_source,
        "data_backend": config.backend,
        "data_locator": config.locator,
        "data_as_of_detail": detail,
        "reference_trading_day": ref.isoformat(),
        "stale_threshold_days": threshold,
        "freshness_calendar": "weekdays_only",
    }
    if not present:
        alert = "未能读取 ifund 数据截至日期，无法确认是否过期"
        base.update(
            {
                "data_as_of": None,
                "data_as_of_field": None,
                "lag_days": None,
                "stale": None,
                "freshness_status": "unknown",
                "freshness_alert": alert,
            }
        )
        return base
    as_of = min(day for _, day in present)
    field = next(name for name, day in present if day == as_of)
    lag = (ref - as_of).days
    stale = lag > threshold
    alert = None
    status = "fresh"
    if stale:
        status = "stale"
        alert = (
            f"数据过期：截至 {as_of.isoformat()}（{field}），"
            f"落后参考交易日 {ref.isoformat()} {lag} 天（阈值 {threshold} 天）。"
            "snap_date / fetch_time 只是生成时间，不代表底层数据已更新"
        )
    base.update(
        {
            "data_as_of": as_of.isoformat(),
            "data_as_of_field": field,
            "lag_days": lag,
            "stale": stale,
            "freshness_status": status,
            "freshness_alert": alert,
        }
    )
    return base


def freshness_from_conn(
    conn: IfundConnection,
    *,
    today: date | None = None,
    threshold_days: int | None = None,
) -> dict[str, Any]:
    return assess_freshness(
        read_as_of_markers(conn),
        conn.config,
        today=today,
        threshold_days=stale_lag_days() if threshold_days is None else threshold_days,
    )


def clear_freshness_cache() -> None:
    with _FRESH_LOCK:
        _FRESH_CACHE.clear()


def probe_ifund_freshness(*, sqlite_path: str | None = None) -> dict[str, Any]:
    cfg = resolve_ifund_config() if not sqlite_path else IfundConfig(
        backend="sqlite",
        path=sqlite_path,
        locator=f"sqlite://{sqlite_path}",
    )
    key = cfg.locator + "|" + reference_today().isoformat() + "|" + str(stale_lag_days())
    now = time.monotonic()
    with _FRESH_LOCK:
        hit = _FRESH_CACHE.get(key)
        if hit and now - hit[0] < _FRESH_TTL_SECONDS:
            return dict(hit[1])
    try:
        conn = connect_ifund(sqlite_path)
    except Exception as exc:  # noqa: BLE001
        info = assess_freshness({}, cfg, threshold_days=stale_lag_days())
        info["freshness_status"] = "unknown"
        info["stale"] = None
        info["freshness_alert"] = f"ifund 连接失败，无法确认数据截至日期：{type(exc).__name__}"
        return info
    try:
        info = freshness_from_conn(conn)
    finally:
        conn.close()
    with _FRESH_LOCK:
        _FRESH_CACHE[key] = (time.monotonic(), dict(info))
    return info


def merge_freshness(payload: dict[str, Any], info: dict[str, Any]) -> dict[str, Any]:
    if payload.get("freshness_status") and payload.get("data_source"):
        return payload
    out = dict(payload)
    for key, value in info.items():
        out[key] = value
    src = str(out.get("source") or "")
    token = info.get("data_source")
    if src and "ifund_sqlite_ro" in src and token == "ifund_mysql":
        out["source"] = src.replace("ifund_sqlite_ro", "ifund_mysql_ro")
    alert = info.get("freshness_alert")
    if alert:
        note = str(out.get("note") or "")
        if alert not in note:
            out["note"] = f"{alert}；{note}" if note else alert
        markdown = out.get("markdown")
        if isinstance(markdown, str) and alert not in markdown:
            out["markdown"] = f"> **数据时效**：{alert}\n\n{markdown}"
    return out


def apply_ifund_freshness(payload: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(payload, dict):
        return payload
    if payload.get("freshness_status") and payload.get("data_source"):
        return payload
    try:
        info = probe_ifund_freshness()
    except Exception as exc:  # noqa: BLE001
        info = {
            "data_source": "ifund_mysql",
            "data_backend": "mysql",
            "data_locator": None,
            "data_as_of": None,
            "data_as_of_field": None,
            "data_as_of_detail": {},
            "reference_trading_day": None,
            "lag_days": None,
            "stale": None,
            "stale_threshold_days": stale_lag_days(),
            "freshness_calendar": "weekdays_only",
            "freshness_status": "unknown",
            "freshness_alert": f"无法标注数据截至日期：{type(exc).__name__}",
        }
    return merge_freshness(payload, info)
