"""Tushare 因子库 L1：目录文件、值缓存、分页与日更回退。"""

from __future__ import annotations

import hashlib
import json
import math
import os
import threading
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from datetime import time as dt_time
from pathlib import Path
from typing import Any

import clients.tushare_client_pool as _pool
from core._timeutil import BJ_TZ
from core.db_config import is_mysql
from core.db_connection import get_connection
from factors.derived_factors import CROSS_SECTION_PCT_LOCAL_FACTORS
from factors.window_factor_store import values_exist
from factors.window_factors import WINDOW_FACTOR_KEYS

FACTOR_CATALOG_PATH = Path(__file__).resolve().parent / "tushare_factor_catalog.json"
LOCAL_FACTOR_CATALOG_PATH = (
    Path(__file__).resolve().parent / "local_factor_catalog.json"
)
PRO_FACTOR_CATALOG_PATH = Path(__file__).resolve().parent / "pro_factor_catalog.json"
EVENT_FACTOR_CATALOG_PATH = (
    Path(__file__).resolve().parent / "event_factor_catalog.json"
)
MARKET_FACTOR_CATALOG_PATH = (
    Path(__file__).resolve().parent / "market_factor_catalog.json"
)
CATALOG_MAX_AGE_SECONDS = 7 * 24 * 3600
# 开放日期/匹配日期快照按抓取时间失效；19:00 为现有日更发布边界（北京时间）。
FACTOR_CACHE_TTL_SECONDS = 30 * 60
FACTOR_PUBLICATION_TIME = dt_time(19, 0)
TUSHARE_MAX_ROWS = 6000
TUSHARE_TS_CODE_BATCH = 2000
MAX_RATE_LIMIT_RETRIES = 3

_local_catalog_lock = threading.Lock()
_local_catalog_cache: tuple[float, list[dict[str, Any]]] | None = None
_pro_catalog_lock = threading.Lock()
_pro_catalog_cache: tuple[float, list[dict[str, Any]]] | None = None
_event_catalog_lock = threading.Lock()
_event_catalog_cache: tuple[float, list[dict[str, Any]]] | None = None
_market_catalog_lock = threading.Lock()
_market_catalog_cache: tuple[float, list[dict[str, Any]]] | None = None

_FACTOR_COLUMNS = ("factor_name", "ts_code", "trade_date", "factor_value")
_RATE_LIMIT_MARKERS = (
    "429",
    "403",
    "rate limit",
    "too many requests",
    "频率",
    "频限",
    "频次",
    "每分钟",
    "访问太频繁",
)


class FactorError(RuntimeError):
    """可安全映射为结构化 HTTP 错误的因子服务异常。"""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        status_code: int = 503,
        extras: dict[str, Any] | None = None,
    ):
        super().__init__(message)
        self.code = code
        self.message = message
        self.status_code = status_code
        self.extras = dict(extras or {})


class TushareRateLimitError(FactorError):
    def __init__(self, message: str):
        super().__init__("tushare_rate_limit", message, status_code=503)


def _is_rate_limit_error(exc: BaseException) -> bool:
    message = str(exc).lower()
    return any(marker in message for marker in _RATE_LIMIT_MARKERS)


def _normalise_sidecar_catalog_item(raw: dict[str, Any]) -> dict[str, Any] | None:
    name = str(raw.get("factor_name") or "").strip()
    if not name:
        return None
    item: dict[str, Any] = {
        "factor_name": name,
        "factor_type": str(raw.get("factor_type") or "").strip(),
        "factor_desc": str(raw.get("factor_desc") or ""),
        "enabled": bool(raw.get("enabled", True)),
    }
    serving = raw.get("serving")
    if serving is not None and str(serving).strip():
        item["serving"] = str(serving).strip()
    return item


def _normalise_local_catalog_item(raw: dict[str, Any]) -> dict[str, Any] | None:
    return _normalise_sidecar_catalog_item(raw)


def _load_sidecar_catalog(
    catalog_path: Path,
    cache_holder: list[tuple[float, list[dict[str, Any]]] | None],
    lock: threading.Lock,
    *,
    use_cache: bool,
) -> list[dict[str, Any]]:
    try:
        mtime = catalog_path.stat().st_mtime
    except OSError:
        return []
    with lock:
        cached = cache_holder[0]
        if use_cache and cached is not None:
            cached_mtime, cached_items = cached
            if cached_mtime == mtime:
                return [dict(item) for item in cached_items]
        try:
            payload = json.loads(catalog_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError, UnicodeDecodeError):
            items: list[dict[str, Any]] = []
        else:
            if not isinstance(payload, list):
                items = []
            else:
                items = []
                for raw in payload:
                    if not isinstance(raw, dict):
                        continue
                    item = _normalise_sidecar_catalog_item(raw)
                    if item is not None:
                        items.append(item)
        if use_cache:
            cache_holder[0] = (mtime, items)
        return [dict(item) for item in items]


_local_catalog_holder: list[tuple[float, list[dict[str, Any]]] | None] = [None]
_pro_catalog_holder: list[tuple[float, list[dict[str, Any]]] | None] = [None]
_event_catalog_holder: list[tuple[float, list[dict[str, Any]]] | None] = [None]
_market_catalog_holder: list[tuple[float, list[dict[str, Any]]] | None] = [None]


def load_local_factor_catalog(
    path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """读取本地计算因子目录；文件缺失或格式错误时返回空列表，不抛错。"""
    catalog_path = Path(path) if path is not None else LOCAL_FACTOR_CATALOG_PATH
    items = _load_sidecar_catalog(
        catalog_path,
        _local_catalog_holder,
        _local_catalog_lock,
        use_cache=path is None,
    )
    global _local_catalog_cache
    _local_catalog_cache = _local_catalog_holder[0]
    return items


def load_pro_factor_catalog(
    path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """读取 stk_factor_pro 技术因子目录；文件缺失或格式错误时返回空列表。"""
    catalog_path = Path(path) if path is not None else PRO_FACTOR_CATALOG_PATH
    items = _load_sidecar_catalog(
        catalog_path,
        _pro_catalog_holder,
        _pro_catalog_lock,
        use_cache=path is None,
    )
    global _pro_catalog_cache
    _pro_catalog_cache = _pro_catalog_holder[0]
    return items


def load_event_factor_catalog(
    path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """读取事件/股东/资金/热度因子目录；文件缺失或格式错误时返回空列表。"""
    catalog_path = Path(path) if path is not None else EVENT_FACTOR_CATALOG_PATH
    items = _load_sidecar_catalog(
        catalog_path,
        _event_catalog_holder,
        _event_catalog_lock,
        use_cache=path is None,
    )
    global _event_catalog_cache
    _event_catalog_cache = _event_catalog_holder[0]
    return items


def load_market_factor_catalog(
    path: str | Path | None = None,
) -> list[dict[str, Any]]:
    """读取市场级因子目录；文件缺失或格式错误时返回空列表。"""
    catalog_path = Path(path) if path is not None else MARKET_FACTOR_CATALOG_PATH
    items = _load_sidecar_catalog(
        catalog_path,
        _market_catalog_holder,
        _market_catalog_lock,
        use_cache=path is None,
    )
    global _market_catalog_cache
    _market_catalog_cache = _market_catalog_holder[0]
    return items


def _lookup_sidecar(
    factor_name: str, items: list[dict[str, Any]]
) -> dict[str, Any] | None:
    wanted = factor_name.strip()
    if not wanted:
        return None
    exact = {item["factor_name"]: item for item in items}
    item = exact.get(wanted)
    if item is not None:
        return item
    folded = {item["factor_name"].casefold(): item for item in items}
    return folded.get(wanted.casefold())


def lookup_local_factor(factor_name: str) -> dict[str, Any] | None:
    return _lookup_sidecar(factor_name, load_local_factor_catalog())


def lookup_pro_factor(factor_name: str) -> dict[str, Any] | None:
    return _lookup_sidecar(factor_name, load_pro_factor_catalog())


def lookup_event_factor(factor_name: str) -> dict[str, Any] | None:
    return _lookup_sidecar(factor_name, load_event_factor_catalog())


def lookup_market_factor(factor_name: str) -> dict[str, Any] | None:
    return _lookup_sidecar(factor_name, load_market_factor_catalog())


def _is_local_catalog_item(item: dict[str, Any]) -> bool:
    return str(item.get("factor_type") or "").casefold() == "local"


def _is_pro_catalog_item(item: dict[str, Any]) -> bool:
    name = str(item.get("factor_name") or "")
    ftype = str(item.get("factor_type") or "").casefold()
    return name.startswith("pro_") and ftype == "technical"


def _is_event_catalog_item(item: dict[str, Any]) -> bool:
    ftype = str(item.get("factor_type") or "").casefold()
    return ftype in {"event", "holder", "flow", "heat"}


def _is_market_catalog_item(item: dict[str, Any]) -> bool:
    return str(item.get("factor_type") or "").casefold() == "market"


def _records(value: Any) -> list[dict[str, Any]]:
    if value is None:
        return []
    if isinstance(value, list):
        return [dict(row) for row in value]
    if hasattr(value, "to_dict"):
        return [dict(row) for row in value.to_dict(orient="records")]
    return [dict(row) for row in value]


def _call_with_retry(
    api_name: str,
    *,
    call_fn: Callable[..., Any] | None = None,
    sleep_fn: Callable[[float], None] = time.sleep,
    max_retries: int = MAX_RATE_LIMIT_RETRIES,
    **kwargs: Any,
) -> Any:
    """调用 Tushare；默认 ttl=0 绕过进程缓存，仅对频限类错误退避重试。"""
    ttl = kwargs.pop("ttl", 0)
    for retry_index in range(max_retries + 1):
        try:
            caller = call_fn or _pool.call
            return caller(api_name, ttl=ttl, **kwargs)
        except Exception as exc:
            if not _is_rate_limit_error(exc):
                raise FactorError(
                    "tushare_upstream_error",
                    f"Tushare {api_name} 调用失败：{exc}",
                ) from exc
            if retry_index >= max_retries:
                raise TushareRateLimitError(
                    f"Tushare {api_name} 频限，退避重试 {max_retries} 次后仍失败"
                ) from exc
            sleep_fn(0.25 * (2**retry_index))
    raise AssertionError("unreachable")


@dataclass(frozen=True)
class CatalogSnapshot:
    items: list[dict[str, Any]]
    synced_at: str
    refreshed: bool


class FactorCatalog:
    """以 JSON 文件持久化 Tushare 目录；文件 mtime 是低频缓存时间。"""

    def __init__(
        self,
        path: str | Path = FACTOR_CATALOG_PATH,
        *,
        max_age_seconds: int = CATALOG_MAX_AGE_SECONDS,
        call_fn: Callable[..., Any] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        now_fn: Callable[[], float] = time.time,
    ) -> None:
        self.path = Path(path)
        self.max_age_seconds = max(0, int(max_age_seconds))
        self.call_fn = call_fn
        self.sleep_fn = sleep_fn
        self.now_fn = now_fn
        self._lock = threading.RLock()

    def _synced_at(self) -> str:
        mtime = self.path.stat().st_mtime
        return datetime.fromtimestamp(mtime, BJ_TZ).isoformat(timespec="seconds")

    def is_fresh(self) -> bool:
        try:
            age = self.now_fn() - self.path.stat().st_mtime
        except OSError:
            return False
        return age <= self.max_age_seconds

    def _read_unlocked(self) -> list[dict[str, Any]]:
        try:
            payload = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError as exc:
            raise FactorError(
                "factor_catalog_unavailable",
                f"因子目录不存在：{self.path}",
            ) from exc
        except (OSError, json.JSONDecodeError) as exc:
            raise FactorError(
                "factor_catalog_invalid",
                f"因子目录无法读取：{exc}",
            ) from exc
        if not isinstance(payload, list):
            raise FactorError(
                "factor_catalog_invalid", "因子目录根节点必须是 JSON 数组"
            )
        items: list[dict[str, Any]] = []
        for raw in payload:
            if (
                not isinstance(raw, dict)
                or not str(raw.get("factor_name") or "").strip()
            ):
                raise FactorError(
                    "factor_catalog_invalid", "因子目录含缺失 factor_name 的条目"
                )
            items.append(
                {
                    "factor_name": str(raw["factor_name"]).strip(),
                    "factor_type": str(raw.get("factor_type") or "").strip(),
                    "factor_desc": str(raw.get("factor_desc") or ""),
                    "enabled": bool(raw.get("enabled", True)),
                }
            )
        return items

    def read_local(self) -> CatalogSnapshot:
        """只读本地目录，即使陈旧也不隐式访问上游。"""
        with self._lock:
            items = self._read_unlocked()
            return CatalogSnapshot(items, self._synced_at(), False)

    def load(self, *, factor_type: str | None = None) -> CatalogSnapshot:
        """新鲜文件直接读；缺失或超过七天则同步全量目录。"""
        snapshot = self.read_local() if self.is_fresh() else self.refresh()
        if factor_type:
            wanted = factor_type.casefold()
            items = [
                item
                for item in snapshot.items
                if item["factor_type"].casefold() == wanted
            ]
            return CatalogSnapshot(items, snapshot.synced_at, snapshot.refreshed)
        return snapshot

    def refresh(self) -> CatalogSnapshot:
        """强制拉取 STK 全量目录并原子替换 JSON，保留人工 enabled 开关。"""
        with self._lock:
            enabled_by_name: dict[str, bool] = {}
            if self.path.is_file():
                try:
                    enabled_by_name = {
                        item["factor_name"]: bool(item["enabled"])
                        for item in self._read_unlocked()
                    }
                except FactorError:
                    enabled_by_name = {}

            raw_rows = _records(
                _call_with_retry(
                    "factor_list",
                    call_fn=self.call_fn,
                    sleep_fn=self.sleep_fn,
                    asset_type="STK",
                    fields="factor_name,factor_type,factor_desc",
                )
            )
            items_by_name: dict[str, dict[str, Any]] = {}
            for row in raw_rows:
                name = str(row.get("factor_name") or "").strip()
                if not name:
                    continue
                items_by_name[name] = {
                    "factor_name": name,
                    "factor_type": str(row.get("factor_type") or "").strip(),
                    # 官方算法全文原样保留，不截断、不摘要。
                    "factor_desc": str(row.get("factor_desc") or ""),
                    "enabled": enabled_by_name.get(name, True),
                }
            if not items_by_name:
                raise FactorError(
                    "factor_catalog_empty", "Tushare factor_list 返回空目录"
                )
            items = sorted(
                items_by_name.values(),
                key=lambda item: (item["factor_type"].casefold(), item["factor_name"]),
            )
            self.path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = self.path.with_name(
                f".{self.path.name}.{os.getpid()}.{threading.get_ident()}.tmp"
            )
            try:
                tmp_path.write_text(
                    json.dumps(items, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
                os.replace(tmp_path, self.path)
            finally:
                try:
                    tmp_path.unlink()
                except FileNotFoundError:
                    pass
            return CatalogSnapshot(items, self._synced_at(), True)

    def resolve_factor_name(self, factor_name: str) -> str:
        wanted = factor_name.strip()
        local = lookup_local_factor(wanted) if wanted else None
        if local is not None:
            if not local.get("enabled", True):
                raise FactorError(
                    "factor_disabled",
                    f"因子已停用：{local['factor_name']}",
                    status_code=400,
                )
            return str(local["factor_name"])
        pro = lookup_pro_factor(wanted) if wanted else None
        if pro is not None:
            if not pro.get("enabled", True):
                raise FactorError(
                    "factor_disabled",
                    f"因子已停用：{pro['factor_name']}",
                    status_code=400,
                )
            return str(pro["factor_name"])
        event = lookup_event_factor(wanted) if wanted else None
        if event is not None:
            if not event.get("enabled", True):
                raise FactorError(
                    "factor_disabled",
                    f"因子已停用：{event['factor_name']}",
                    status_code=400,
                )
            return str(event["factor_name"])
        market = lookup_market_factor(wanted) if wanted else None
        if market is not None:
            if not market.get("enabled", True):
                raise FactorError(
                    "factor_disabled",
                    f"因子已停用：{market['factor_name']}",
                    status_code=400,
                )
            return str(market["factor_name"])
        snapshot = self.read_local()
        exact = {item["factor_name"]: item for item in snapshot.items}
        item = exact.get(wanted)
        if item is None:
            folded = {
                catalog_item["factor_name"].casefold(): catalog_item
                for catalog_item in snapshot.items
            }
            item = folded.get(wanted.casefold())
        if item is None:
            raise FactorError(
                "unknown_factor",
                f"因子不在本地目录中：{wanted}",
                status_code=404,
                extras={
                    "hint": (
                        "GET /api/v1/tushare/factor/list 可查看合法因子清单；"
                        "可用 q 做模糊搜索，不要猜测未收录名"
                    ),
                    "did_you_mean": [],
                },
            )
        if not item["enabled"]:
            raise FactorError(
                "factor_disabled",
                f"因子已停用：{item['factor_name']}",
                status_code=400,
            )
        return str(item["factor_name"])


_SQLITE_FACTOR_SCHEMA = """
CREATE TABLE IF NOT EXISTS factor_cache (
    trade_date TEXT NOT NULL,
    factor_name TEXT NOT NULL,
    ts_code TEXT NOT NULL,
    factor_value REAL NULL,
    fetched_at TEXT NOT NULL,
    PRIMARY KEY (trade_date, factor_name, ts_code)
);
CREATE INDEX IF NOT EXISTS idx_factor_cache_factor_date
    ON factor_cache(factor_name, trade_date);
CREATE TABLE IF NOT EXISTS factor_cache_requests (
    query_key TEXT PRIMARY KEY,
    params_json TEXT NOT NULL,
    as_of TEXT NULL,
    row_count INTEGER NOT NULL,
    fetched_at TEXT NOT NULL
);
"""


@dataclass(frozen=True)
class CacheEntry:
    rows: list[dict[str, Any]]
    as_of: str | None
    fetched_at: datetime | None = None


def _normalise_factor_value(value: Any) -> float | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _normalise_query(query: dict[str, str | None]) -> dict[str, str]:
    out = {
        key: str(value).strip()
        for key, value in query.items()
        if value is not None and str(value).strip()
    }
    if "ts_code" in out:
        out["ts_code"] = ",".join(_split_ts_codes(out["ts_code"]))
    return out


def _query_key(query: dict[str, str | None]) -> tuple[str, str]:
    # 公式/复权版本尚未纳入 key，TTL 只限制抓取年龄。
    # 窗口因子不走这张缓存：只读 gzip，避免 --force / --refresh-basis 被挡住。
    payload = json.dumps(
        _normalise_query(query),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest(), payload


class FactorCacheStore:
    """双后端因子缓存；请求覆盖元数据防止把局部行误当完整快照。"""

    def __init__(self, db_path: str | None = None) -> None:
        self.db_path = db_path
        self._schema_ready = False
        self._schema_lock = threading.Lock()

    def _ensure_dev_schema(self) -> None:
        # MySQL 生产严格走 migration，不让 API 请求隐式执行 DDL。
        if self.db_path is None and is_mysql():
            return
        if self._schema_ready:
            return
        with self._schema_lock:
            if self._schema_ready:
                return
            conn = get_connection(db_path=self.db_path)
            try:
                conn.executescript(_SQLITE_FACTOR_SCHEMA)
                conn.commit()
                self._schema_ready = True
            finally:
                conn.close()

    def ensure_schema(self) -> None:
        """显式初始化开发/测试 SQLite schema。"""
        self._ensure_dev_schema()

    def _connect(self):
        self._ensure_dev_schema()
        return get_connection(db_path=self.db_path)

    @staticmethod
    def _selection_query(
        query: dict[str, str], as_of: str | None
    ) -> tuple[str, list[Any]]:
        where: list[str] = []
        args: list[Any] = []
        if query.get("factor_name"):
            where.append("factor_name = %s")
            args.append(query["factor_name"])
        codes = _split_ts_codes(query.get("ts_code"))
        if codes:
            placeholders = ",".join(["%s"] * len(codes))
            where.append(f"ts_code IN ({placeholders})")
            args.extend(codes)
        if query.get("trade_date"):
            where.append("trade_date = %s")
            args.append(as_of or query["trade_date"])
        else:
            if query.get("start_date"):
                where.append("trade_date >= %s")
                args.append(query["start_date"])
            if query.get("end_date"):
                where.append("trade_date <= %s")
                args.append(query["end_date"])
        clause = " AND ".join(where) if where else "1 = 1"
        sql = (
            "SELECT factor_name, ts_code, trade_date, factor_value "
            f"FROM factor_cache WHERE {clause} "
            "ORDER BY trade_date, factor_name, ts_code"
        )
        return sql, args

    def load(self, query: dict[str, str | None]) -> CacheEntry | None:
        key, _ = _query_key(query)
        normalised = _normalise_query(query)
        conn = self._connect()
        try:
            cur = conn.cursor()
            cur.execute(
                "SELECT as_of, row_count, fetched_at FROM factor_cache_requests WHERE query_key = %s",
                (key,),
            )
            marker = cur.fetchone()
            if marker is None:
                return None
            row_count = int(marker["row_count"])
            as_of = str(marker["as_of"]) if marker["as_of"] else None
            sql, args = self._selection_query(normalised, as_of)
            cur.execute(sql, args)
            rows = [
                {
                    "factor_name": str(row["factor_name"]),
                    "ts_code": str(row["ts_code"]),
                    "trade_date": str(row["trade_date"]),
                    "factor_value": _normalise_factor_value(row["factor_value"]),
                }
                for row in cur.fetchall()
            ]
            # 重叠查询可能让值表多出行；覆盖标记不再完整时强制回源。
            if len(rows) != row_count:
                return None
            raw_fetched_at = marker["fetched_at"]
            try:
                fetched_at = (
                    raw_fetched_at
                    if isinstance(raw_fetched_at, datetime)
                    else datetime.fromisoformat(str(raw_fetched_at))
                )
                fetched_at = (
                    fetched_at.replace(tzinfo=BJ_TZ)
                    if fetched_at.tzinfo is None
                    else fetched_at.astimezone(BJ_TZ)
                )
            except (ValueError, TypeError):
                fetched_at = None
            return CacheEntry(rows, as_of, fetched_at)
        except Exception as exc:
            raise FactorError(
                "factor_cache_unavailable", f"因子缓存读取失败：{exc}"
            ) from exc
        finally:
            conn.close()

    def store(
        self,
        query: dict[str, str | None],
        rows: Iterable[dict[str, Any]],
        *,
        as_of: str | None,
        fetched_at: datetime | None = None,
    ) -> None:
        key, payload = _query_key(query)
        materialised = list(rows)
        fetched_at = fetched_at or datetime.now(BJ_TZ)
        if fetched_at.tzinfo is None:
            fetched_at = fetched_at.replace(tzinfo=BJ_TZ)
        fetched_at = fetched_at.astimezone(BJ_TZ).strftime("%Y-%m-%d %H:%M:%S.%f")
        values = [
            (
                str(row["trade_date"]),
                str(row["factor_name"]),
                str(row["ts_code"]),
                _normalise_factor_value(row.get("factor_value")),
                fetched_at,
            )
            for row in materialised
        ]
        conn = self._connect()
        try:
            cur = conn.cursor()
            if values:
                cur.executemany(
                    "INSERT INTO factor_cache "
                    "(trade_date, factor_name, ts_code, factor_value, fetched_at) "
                    "VALUES (%s, %s, %s, %s, %s) "
                    "ON CONFLICT(trade_date, factor_name, ts_code) DO UPDATE SET "
                    "factor_value = excluded.factor_value, fetched_at = excluded.fetched_at",
                    values,
                )
            cur.execute(
                "INSERT INTO factor_cache_requests "
                "(query_key, params_json, as_of, row_count, fetched_at) "
                "VALUES (%s, %s, %s, %s, %s) "
                "ON CONFLICT(query_key) DO UPDATE SET "
                "params_json = excluded.params_json, as_of = excluded.as_of, "
                "row_count = excluded.row_count, fetched_at = excluded.fetched_at",
                (key, payload, as_of, len(materialised), fetched_at),
            )
            conn.commit()
        except Exception as exc:
            conn.rollback()
            raise FactorError(
                "factor_cache_unavailable", f"因子缓存写入失败：{exc}"
            ) from exc
        finally:
            conn.close()


def _split_ts_codes(raw: str | None) -> list[str]:
    if not raw:
        return []
    seen: set[str] = set()
    out: list[str] = []
    for part in str(raw).split(","):
        code = part.strip().upper()
        if code and code not in seen:
            seen.add(code)
            out.append(code)
    return out


def _ts_code_match_keys(raw: str | None) -> set[str]:
    """规范化后的代码集合（大写，去重）。

    带交易所后缀的代码只保留其自身，不再额外加入裸代码。
    旧实现会把 000001.SZ / 000001.SH 都摊成 {000001}，
    集合求交会把上证指数和深市个股当成同一标的。
    真正的 with_pct 过滤见 _ts_code_row_matches，不要用本函数求交。
    """
    return set(_split_ts_codes(raw))


def _ts_code_row_matches(row_code: str | None, wanted_codes: list[str]) -> bool:
    """with_pct 过滤：带后缀只精确匹配；无后缀查询按裸代码命中各交易所。

    CR 原文「只在双方都没后缀时才允许裸代码匹配」对 Tushare 行不适用——
    快照几乎总是 000001.SZ 这种带后缀代码，严格双方无后缀会让无后缀查询空集。
    因此：查询带后缀 → 大小写不敏感精确匹配；查询无后缀 → 按裸代码匹配
    （000001 仍命中 000001.SZ 与 000001.SH，这是历史无后缀语义，不是串代码）。
    """
    row = str(row_code or "").strip().upper()
    if not row:
        return False
    row_bare = row.split(".", 1)[0]
    for wanted in wanted_codes:
        query = str(wanted).strip().upper()
        if not query:
            continue
        if "." in query:
            if row == query:
                return True
        elif row_bare == query:
            return True
    return False


def _filter_rows_by_ts_codes(
    rows: list[dict[str, Any]], codes: list[str]
) -> list[dict[str, Any]]:
    wanted = [code for code in codes if str(code).strip()]
    if not wanted:
        return list(rows)
    return [row for row in rows if _ts_code_row_matches(row.get("ts_code"), wanted)]


def _resolve_pct_cross_date(
    trade_date: str | None,
    start_date: str | None,
    end_date: str | None,
) -> str | None:
    """with_pct 只算单日全市场横截面，不按区间逐日分位。

    取舍：逐日分位要对区间内每个交易日拉全市场快照并分别 rank，
    上游次数、缓存键和回退路径都会放大，改动面超出本缺陷的修复成本。
    因此区间请求收成一天。优先级 end_date > trade_date > start_date。
    调用方必须把实际覆盖日写入响应 pct_cross_date，禁止静默省略。
    """
    return end_date or trade_date or start_date


def _normalise_value_rows(value: Any) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for raw in _records(value):
        if any(raw.get(column) is None for column in _FACTOR_COLUMNS[:3]):
            continue
        rows.append(
            {
                "factor_name": str(raw["factor_name"]),
                "ts_code": str(raw["ts_code"]),
                "trade_date": str(raw["trade_date"]).replace("-", "")[:8],
                "factor_value": _normalise_factor_value(raw.get("factor_value")),
            }
        )
    return rows


def _dedupe_rows(rows: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    by_key: dict[tuple[str, str, str], dict[str, Any]] = {}
    for row in rows:
        key = (row["factor_name"], row["ts_code"], row["trade_date"])
        by_key[key] = row
    return sorted(
        by_key.values(),
        key=lambda row: (row["trade_date"], row["factor_name"], row["ts_code"]),
    )


def _validate_date(name: str, value: str | None) -> str | None:
    if value is None or not value.strip():
        return None
    compact = value.strip()
    if len(compact) != 8 or not compact.isdigit():
        raise FactorError("invalid_date", f"{name} 必须为 YYYYMMDD", status_code=400)
    try:
        date.fromisoformat(f"{compact[:4]}-{compact[4:6]}-{compact[6:]}")
    except ValueError as exc:
        raise FactorError(
            "invalid_date", f"{name} 不是有效日期：{compact}", status_code=400
        ) from exc
    return compact


def _percent_rank(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """按因子+交易日做 M±5σ 截断后平均秩分位；null 不参与。"""
    result = [dict(row, pct_rank=None) for row in rows]
    groups: dict[tuple[str, str], list[tuple[int, float]]] = {}
    for index, row in enumerate(result):
        value = row.get("factor_value")
        if value is not None:
            groups.setdefault((row["factor_name"], row["trade_date"]), []).append(
                (index, float(value))
            )
    for values in groups.values():
        raw = [value for _, value in values]
        mean = sum(raw) / len(raw)
        variance = sum((value - mean) ** 2 for value in raw) / len(raw)
        std = math.sqrt(variance)
        lower, upper = mean - 5 * std, mean + 5 * std
        ranked = sorted(
            (min(upper, max(lower, value)), index) for index, value in values
        )
        pos = 0
        count = len(ranked)
        while pos < count:
            end = pos + 1
            while end < count and ranked[end][0] == ranked[pos][0]:
                end += 1
            average_rank = (pos + end - 1) / 2
            pct = average_rank / (count - 1) if count > 1 else 1.0
            for _, row_index in ranked[pos:end]:
                result[row_index]["pct_rank"] = round(pct, 8)
            pos = end
    return result


def _format_window_factor_note(
    algo_version: str | None,
    price_basis: str | None,
    generated_at: str | None,
) -> str:
    """窗口因子说明：版本字段与 gzip 结果文件一致，供调用方核对重算。"""

    def shown(value: str | None) -> str:
        return value if value else "null"

    return (
        "由 fin-data 预计算落盘提供（gzip 为唯一读路径，不写入 factor_cache）；"
        f"algo_version={shown(algo_version)}，"
        f"price_basis={shown(price_basis)}，"
        f"generated_at={shown(generated_at)}；"
        "窗口类技术因子仅已预热日可查，支持全市场横截面分位"
    )


class TushareFactorService:
    def __init__(
        self,
        catalog: FactorCatalog | None = None,
        cache: FactorCacheStore | None = None,
        *,
        call_fn: Callable[..., Any] | None = None,
        sleep_fn: Callable[[float], None] = time.sleep,
        now_fn: Callable[[], datetime] | None = None,
    ) -> None:
        self.catalog = catalog or FactorCatalog(call_fn=call_fn, sleep_fn=sleep_fn)
        self.cache = cache or FactorCacheStore()
        self.call_fn = call_fn
        self.sleep_fn = sleep_fn
        self.now_fn = now_fn or (lambda: datetime.now(BJ_TZ))

    def list_catalog(
        self,
        factor_type: str | None = None,
        q: str | None = None,
        brief: bool = False,
    ) -> dict[str, Any]:
        snapshot = self.catalog.load()
        items = [
            *snapshot.items,
            *load_local_factor_catalog(),
            *load_pro_factor_catalog(),
            *load_event_factor_catalog(),
            *load_market_factor_catalog(),
        ]
        if factor_type:
            wanted_type = factor_type.casefold()
            items = [
                item for item in items if item["factor_type"].casefold() == wanted_type
            ]
        needle = (q or "").strip().casefold()
        if needle:
            items = [
                item
                for item in items
                if needle in item["factor_name"].casefold()
                or needle in item["factor_type"].casefold()
                or needle in item["factor_desc"].casefold()
            ]
        local_count = sum(1 for item in items if _is_local_catalog_item(item))
        pro_count = sum(1 for item in items if _is_pro_catalog_item(item))
        event_count = sum(1 for item in items if _is_event_catalog_item(item))
        market_count = sum(1 for item in items if _is_market_catalog_item(item))
        if brief:
            items = [
                {
                    "factor_name": item["factor_name"],
                    "factor_type": item["factor_type"],
                    "enabled": item["enabled"],
                }
                for item in items
            ]
        return {
            "source": "TS",
            "cached": not snapshot.refreshed,
            "as_of": snapshot.synced_at,
            "count": len(items),
            "local_count": local_count,
            "pro_count": pro_count,
            "event_count": event_count,
            "market_count": market_count,
            "items": items,
        }

    def _call(self, api_name: str, **kwargs: Any) -> Any:
        if api_name == "stk_factor_pro":
            kwargs.setdefault("ttl", 30 * 60)
        return _call_with_retry(
            api_name,
            call_fn=self.call_fn,
            sleep_fn=self.sleep_fn,
            **kwargs,
        )

    def _stock_universe(self) -> list[str]:
        codes: set[str] = set()
        for status in ("L", "D", "P"):
            rows = _records(
                self._call("stock_basic", list_status=status, fields="ts_code")
            )
            codes.update(
                str(row.get("ts_code") or "").strip().upper()
                for row in rows
                if row.get("ts_code")
            )
        if not codes:
            raise FactorError(
                "tushare_pagination_unavailable",
                "factor_value 达到 6000 条上限，但无法取得股票代码目录进行分页",
                status_code=502,
            )
        return sorted(codes)

    def _estimated_combinations(self, query: dict[str, str]) -> int:
        if query.get("factor_name"):
            factor_count = 1
        else:
            factor_count = max(1, len(self.catalog.read_local().items))
        date_count = 1
        if query.get("start_date") and query.get("end_date"):
            start_raw = query["start_date"]
            end_raw = query["end_date"]
            start = date.fromisoformat(
                f"{start_raw[:4]}-{start_raw[4:6]}-{start_raw[6:]}"
            )
            end = date.fromisoformat(f"{end_raw[:4]}-{end_raw[4:6]}-{end_raw[6:]}")
            date_count = max(1, (end - start).days + 1)
        return factor_count * date_count

    def _batch_size(self, query: dict[str, str]) -> int:
        combinations = self._estimated_combinations(query)
        # 5999 而不是 6000：返回恰好 6000 时仍可判断为疑似截断。
        return min(TUSHARE_TS_CODE_BATCH, max(1, 5999 // combinations))

    def _factor_value_call(self, query: dict[str, str]) -> list[dict[str, Any]]:
        return _normalise_value_rows(self._call("factor_value", **query))

    def _fetch_code_batch(
        self, query: dict[str, str], codes: list[str]
    ) -> list[dict[str, Any]]:
        part_query = dict(query, ts_code=",".join(codes))
        rows = self._factor_value_call(part_query)
        if len(rows) < TUSHARE_MAX_ROWS:
            return rows
        if len(codes) <= 1:
            raise FactorError(
                "tushare_result_limit",
                "单只股票查询仍达到 6000 条上限，请缩小日期范围或指定 factor_name",
                status_code=400,
            )
        middle = len(codes) // 2
        return self._fetch_code_batch(query, codes[:middle]) + self._fetch_code_batch(
            query, codes[middle:]
        )

    def _fetch_rows(self, query: dict[str, str]) -> list[dict[str, Any]]:
        requested_codes = _split_ts_codes(query.get("ts_code"))
        batch_size = self._batch_size(query)
        if len(requested_codes) > batch_size:
            rows: list[dict[str, Any]] = []
            base_query = {
                key: value for key, value in query.items() if key != "ts_code"
            }
            for offset in range(0, len(requested_codes), batch_size):
                rows.extend(
                    self._fetch_code_batch(
                        base_query, requested_codes[offset : offset + batch_size]
                    )
                )
            return _dedupe_rows(rows)

        rows = self._factor_value_call(query)
        if len(rows) < TUSHARE_MAX_ROWS:
            return _dedupe_rows(rows)

        if requested_codes:
            base_query = {
                key: value for key, value in query.items() if key != "ts_code"
            }
            return _dedupe_rows(self._fetch_code_batch(base_query, requested_codes))

        # 无代码过滤且命中上限：用全量股票目录分批重取，调用方无需感知。
        universe = self._stock_universe()
        paged: list[dict[str, Any]] = []
        for offset in range(0, len(universe), batch_size):
            paged.extend(
                self._fetch_code_batch(query, universe[offset : offset + batch_size])
            )
        return _dedupe_rows(paged)

    def _fallback_trade_dates(self, requested_date: str) -> list[str]:
        requested = date.fromisoformat(
            f"{requested_date[:4]}-{requested_date[4:6]}-{requested_date[6:]}"
        )
        start = (requested - timedelta(days=40)).strftime("%Y%m%d")
        rows = _records(
            self._call(
                "trade_cal",
                exchange="SSE",
                start_date=start,
                end_date=requested_date,
                is_open=1,
                fields="cal_date,is_open",
            )
        )
        dates = {
            str(row.get("cal_date") or "").replace("-", "")[:8]
            for row in rows
            if str(row.get("is_open", "1")) in {"1", "True", "true"}
        }
        return sorted(
            (date for date in dates if date and date < requested_date), reverse=True
        )[:10]

    def _can_use_cache(
        self, query: dict[str, str], entry: CacheEntry, now: datetime
    ) -> bool:
        now = now.replace(tzinfo=BJ_TZ) if now.tzinfo is None else now.astimezone(BJ_TZ)
        requested = query.get("trade_date")
        today = now.strftime("%Y%m%d")
        if requested and requested > today:
            return False
        if requested and requested != today and entry.as_of != requested:
            return False
        # 保留当日空值/昨日回退在晚间持续回源的行为，即使刚刚抓取也不能复用。
        if (
            requested == today
            and entry.as_of != requested
            and now.time() >= FACTOR_PUBLICATION_TIME
        ):
            return False
        if entry.fetched_at is None:
            return False
        fetched_at = entry.fetched_at
        fetched_at = (
            fetched_at.replace(tzinfo=BJ_TZ)
            if fetched_at.tzinfo is None
            else fetched_at.astimezone(BJ_TZ)
        )
        age = (now - fetched_at).total_seconds()
        if not 0 <= age < FACTOR_CACHE_TTL_SECONDS:
            return False
        # 18:59 抓取的非空快照不能在 19:00 发布后继续当作完整数据。
        publication = datetime.combine(
            now.date(), FACTOR_PUBLICATION_TIME, tzinfo=BJ_TZ
        )
        if not requested or requested == today:
            return not (fetched_at < publication <= now)
        return True

    def query_values(
        self,
        *,
        ts_code: str | None = None,
        factor_name: str | None = None,
        trade_date: str | None = None,
        start_date: str | None = None,
        end_date: str | None = None,
        with_pct: bool = False,
    ) -> dict[str, Any]:
        codes = _split_ts_codes(ts_code)
        if not codes and not (factor_name and factor_name.strip()):
            raise FactorError(
                "invalid_parameters",
                "ts_code 与 factor_name 至少提供一个",
                status_code=400,
            )
        trade_date = _validate_date("trade_date", trade_date)
        start_date = _validate_date("start_date", start_date)
        end_date = _validate_date("end_date", end_date)
        if trade_date and (start_date or end_date):
            raise FactorError(
                "invalid_parameters",
                "trade_date 不能与 start_date/end_date 同时使用",
                status_code=400,
            )
        if start_date and end_date and start_date > end_date:
            raise FactorError(
                "invalid_date_range", "start_date 不能晚于 end_date", status_code=400
            )
        canonical_factor = None
        if factor_name and factor_name.strip():
            canonical_factor = self.catalog.resolve_factor_name(factor_name)
        is_local = bool(canonical_factor and lookup_local_factor(canonical_factor))
        is_pro = bool(canonical_factor and lookup_pro_factor(canonical_factor))
        is_event = bool(canonical_factor and lookup_event_factor(canonical_factor))
        is_market = bool(canonical_factor and lookup_market_factor(canonical_factor))
        is_window = bool(canonical_factor and canonical_factor in WINDOW_FACTOR_KEYS)
        if with_pct and is_market:
            raise FactorError(
                "market_factor_pct_unsupported",
                "市场级因子无个股横截面分位，不支持 with_pct",
                status_code=400,
            )
        if with_pct and is_local:
            local_name = canonical_factor or ""
            if local_name in WINDOW_FACTOR_KEYS:
                pct_day = _resolve_pct_cross_date(trade_date, start_date, end_date)
                if pct_day and not values_exist(pct_day):
                    raise FactorError(
                        "window_factor_unavailable",
                        f"窗口因子 {pct_day} 尚未预热（结果文件缺失），不放行 with_pct",
                        status_code=503,
                    )
            elif local_name not in CROSS_SECTION_PCT_LOCAL_FACTORS:
                raise FactorError(
                    "local_factor_pct_unsupported",
                    "本地计算因子无横截面分位，不支持 with_pct；口径仅提供原始值",
                    status_code=400,
                )
        if with_pct and not canonical_factor:
            raise FactorError(
                "invalid_parameters",
                "with_pct=true 必须指定 factor_name，才能在全市场横截面上计算分位",
                status_code=400,
            )
        pct_cross_date = (
            _resolve_pct_cross_date(trade_date, start_date, end_date)
            if with_pct
            else None
        )
        if with_pct and not pct_cross_date:
            raise FactorError(
                "pct_requires_market_snapshot",
                "with_pct=true 至少需要一个日期（trade_date / start_date / end_date）来确定横截面日",
                status_code=400,
            )

        # with_pct 取数/缓存必须用「全市场 + 横截面日」，避免局部代码或区间把分位算错、缓存串键。
        # 区间参数在此处被丢掉：分位只覆盖 _resolve_pct_cross_date 收成的那一天，
        # 真实覆盖日由响应 pct_cross_date 回填，调用方据此观察，而不是以为拿到了区间逐日分位。
        fetch_codes = [] if with_pct else codes
        fetch_trade_date = pct_cross_date if with_pct else trade_date
        fetch_start_date = None if with_pct else start_date
        fetch_end_date = None if with_pct else end_date
        query = _normalise_query(
            {
                "ts_code": ",".join(fetch_codes) if fetch_codes else None,
                "factor_name": canonical_factor,
                "trade_date": fetch_trade_date,
                "start_date": fetch_start_date,
                "end_date": fetch_end_date,
            }
        )
        now = self.now_fn()
        # 窗口因子的权威结果在 gzip。factor_cache 的 key 不含 algo_version /
        # price_basis，命中后会把 --force / --refresh-basis 的新版本挡住最多 30 分钟。
        if is_window:
            cache_hit = False
        else:
            entry = self.cache.load(query)
            cache_hit = entry is not None and self._can_use_cache(query, entry, now)
        if cache_hit:
            assert entry is not None
            rows = entry.rows
            as_of = entry.as_of
        else:
            if is_local:
                from factors.local_factors import compute_local_values

                rows = compute_local_values(
                    canonical_factor or "",
                    call_fn=self._call,
                    ts_codes=fetch_codes,
                    trade_date=fetch_trade_date,
                    start_date=fetch_start_date,
                    end_date=fetch_end_date,
                    now=now,
                )
            elif is_pro:
                from factors.pro_tech_factors import compute_pro_values

                rows = compute_pro_values(
                    canonical_factor or "",
                    call_fn=self._call,
                    ts_codes=fetch_codes,
                    trade_date=fetch_trade_date,
                    start_date=fetch_start_date,
                    end_date=fetch_end_date,
                    now=now,
                )
            elif is_event:
                from factors.event_factors import compute_event_values

                rows = compute_event_values(
                    canonical_factor or "",
                    call_fn=self._call,
                    ts_codes=fetch_codes,
                    trade_date=fetch_trade_date,
                    start_date=fetch_start_date,
                    end_date=fetch_end_date,
                    now=now,
                )
            elif is_market:
                from factors.market_factors import compute_market_values

                rows = compute_market_values(
                    canonical_factor or "",
                    call_fn=self._call,
                    ts_codes=fetch_codes,
                    trade_date=fetch_trade_date,
                    start_date=fetch_start_date,
                    end_date=fetch_end_date,
                    now=now,
                )
            else:
                rows = self._fetch_rows(query)
            as_of = max((row["trade_date"] for row in rows), default=fetch_trade_date)
            is_today = fetch_trade_date == now.strftime("%Y%m%d")
            # 当前交易日空响应不能成为永久负缓存；更新完成前持续允许回源。
            if not rows and is_today:
                as_of = None
            # 发布时点因来源而异；以该来源的实际非空截面确定最近数据日。
            # local/event 已在各自计算器中按事件日期及回溯窗口取值。
            if (
                not rows
                and fetch_trade_date
                and fetch_trade_date <= now.strftime("%Y%m%d")
                and not is_local
                and not is_event
                and not is_market
            ):
                for fallback_date in self._fallback_trade_dates(fetch_trade_date):
                    if is_pro:
                        rows = compute_pro_values(
                            canonical_factor or "",
                            call_fn=self._call,
                            ts_codes=fetch_codes,
                            trade_date=fallback_date,
                            now=now,
                        )
                    else:
                        fallback_query = dict(query, trade_date=fallback_date)
                        rows = self._fetch_rows(fallback_query)
                    if rows:
                        as_of = max(row["trade_date"] for row in rows)
                        break
                if not rows:
                    as_of = None
            # 交易所覆盖率不达标的快照不能进缓存，否则残缺截面会被反复对外提供。
            # 窗口因子同样不写 factor_cache：重算后的 gzip 必须立刻可见。
            degraded = bool(getattr(rows, "degraded", False))
            if not degraded and not is_window:
                self.cache.store(query, rows, as_of=as_of, fetched_at=self.now_fn())

        window_algo = getattr(rows, "algo_version", None) if is_window else None
        window_basis = getattr(rows, "price_basis", None) if is_window else None
        window_generated = getattr(rows, "generated_at", None) if is_window else None
        if is_local:
            if is_window:
                note = _format_window_factor_note(
                    window_algo, window_basis, window_generated
                )
            elif (canonical_factor or "") in CROSS_SECTION_PCT_LOCAL_FACTORS:
                note = (
                    "由 fin-data 直接计算提供（同 /factor/value）；"
                    "派生技术因子支持全市场横截面分位"
                )
            else:
                note = (
                    "由 fin-data 直接计算提供（同 /factor/value）；"
                    "本地计算因子无横截面分位，仅原始值"
                )
        elif is_pro:
            note = (
                "stk_factor_pro 前复权（qfq）；"
                "Tushare 技术因子日更、非实时；每日约 18:30-19:30 更新"
            )
        elif is_event:
            note = (
                "由 fin-data 直接计算提供（同 /factor/value）；"
                "事件/股东/资金/热度因子按各条目口径取值"
            )
        elif is_market:
            note = (
                "由 fin-data 直接计算提供（同 /factor/value）；"
                "市场级因子为全市场单一值，无个股横截面分位"
            )
        else:
            note = "Tushare 因子值日更、非实时；每日约 18:30-19:30 更新"
        output_rows = _percent_rank(rows) if with_pct else list(rows)
        if with_pct and codes:
            output_rows = _filter_rows_by_ts_codes(output_rows, codes)
        payload: dict[str, Any] = {
            "source": "TS",
            "cached": cache_hit,
            "as_of": as_of,
            "requested_date": trade_date,
            "data_date": max((row["trade_date"] for row in rows), default=None),
            "count": len(output_rows),
            "items": output_rows,
            "note": note,
        }
        if is_window:
            payload["algo_version"] = window_algo
            payload["price_basis"] = window_basis
            payload["generated_at"] = window_generated
        if fetch_trade_date and as_of and as_of != fetch_trade_date:
            payload["requested_trade_date"] = fetch_trade_date
            payload["fallback"] = True
        if not cache_hit and bool(getattr(rows, "degraded", False)):
            payload["degraded"] = True
            coverage = getattr(rows, "coverage", None)
            if coverage:
                payload["coverage"] = coverage
        if with_pct:
            payload["pct_method"] = (
                "cross_sectional_rank_after_mean_plus_minus_5sigma_clip"
            )
            payload["pct_scope"] = "market"
            # 有数据用截面内实际交易日（含回退日）；无数据仍回填请求收成日，保证字段总在。
            observed_cross = max((row["trade_date"] for row in rows), default=None)
            payload["pct_cross_date"] = observed_cross or pct_cross_date
            if start_date or end_date:
                payload["note"] = (
                    f"{note}；with_pct 只计算单日全市场横截面，"
                    f"本次分位实际覆盖 {payload['pct_cross_date']}，"
                    "不按 start_date/end_date 逐日分位"
                )
            if codes:
                payload["filtered_by"] = "ts_code"
                payload["filtered_count"] = len(output_rows)
        return payload
