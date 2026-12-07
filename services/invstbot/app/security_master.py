"""Local security lookup and bounded-memory fin-data synchronization."""

from __future__ import annotations

import logging
import threading
import time

import httpx
import ijson

from . import config
from .db import _is_mysql_conn, get_conn, table_columns
from .fin_data_token import fin_data_headers
from .open_financedb import OpenFinanceDbError
from .open_masterdata import fetch_all_rows
from .instrument_sync import (
    INSTRUMENTS_PATH,
    PAGE_LIMIT,
    MasterUnavailable,
    master_queries,
    master_tuple,
)

logger = logging.getLogger(__name__)
BATCH_SIZE = 500
METALS = {"XAUUSD": ("伦敦金", "London Gold"), "XAGUSD": ("伦敦银", "London Silver")}
_sync_lock = threading.Lock()
_sync_running = False
_retry_after = 0.0


def lookup_security_name(symbol: str, market: str) -> str | None:
    """Exact local lookup only: notifications must not start a catalog sync."""
    from templates.task_scripts._common import normalize_security

    try:
        if str(symbol).strip().upper() in METALS:
            code, market = str(symbol).strip().upper(), "GLOBAL"
        else:
            code, market = normalize_security(symbol, market)
        with get_conn() as conn:
            row = conn.execute(
                "SELECT name FROM security_master WHERE ts_code = ? AND market = ? LIMIT 1",
                (code, market),
            ).fetchone()
        return row["name"] if row else None
    except Exception:
        logger.warning("watch security name lookup unavailable", exc_info=True)
        return None


def _stream_items(client, path, params, headers=None):
    """Parse the items array incrementally, including non-paginated endpoints."""
    pending = ijson.sendable_list()
    parser = ijson.items_coro(pending, "items.item", use_float=True)
    try:
        with client.stream("GET", path, params=params, headers=headers) as response:
            response.raise_for_status()
            for chunk in response.iter_bytes(chunk_size=16384):
                try:
                    parser.send(chunk)
                finally:
                    yield from pending
                    pending.clear()
        parser.close()
    finally:
        # On an interrupted stream close may itself report incomplete JSON.
        try:
            parser.close()
        except ValueError:
            pass


def _map_row(row, kind, now, *, source=None):
    if not isinstance(row, dict):
        return None
    code = str(row.get("ts_code") or row.get("symbol") or "").strip().upper()
    if not code:
        return None
    if kind == "fund" and (
        str(row.get("status") or "").upper() == "D"
        or code.rsplit(".", 1)[-1] not in {"SH", "SZ", "BJ"}
    ):
        return None
    market = {"stock": "A", "fund": "A", "hk": "HK", "us": "US"}[kind]
    if kind == "us":
        code = code.removesuffix(".US")
        symbol = code
    else:
        symbol = code.split(".")[0]
        if not symbol.isascii() or not symbol.isdigit():
            return None
        if kind == "hk":
            symbol = symbol.zfill(5)
            code = f"{symbol}.HK"
        elif "." not in code:
            exchange = str(row.get("exchange") or "").upper()
            suffix = {"SSE": "SH", "SZSE": "SZ", "BSE": "BJ"}.get(exchange, exchange)
            if suffix not in {"SH", "SZ", "BJ"}:
                suffix = (
                    "BJ"
                    if symbol.startswith(("4", "8", "92"))
                    else "SH"
                    if symbol.startswith(("5", "6", "9"))
                    else "SZ"
                )
            code = f"{symbol}.{suffix}"
    name = str(
        row.get("cnname")
        or row.get("name")
        or row.get("csname")
        or row.get("fullname")
        or row.get("extname")
        or symbol
    )
    name_en = (
        row.get("name_en")
        or row.get("enname")
        or row.get("fullname_en")
        or (row.get("name") if row.get("cnname") else None)
    )
    source = source or f"tushare/{kind}/basic"
    return (
        symbol,
        code,
        name[:64],
        str(name_en)[:128] if name_en else None,
        market,
        kind,
        source,
        now,
    )


def _upsert_batch(conn, batch):
    if not batch:
        return
    rows = batch
    profile = len(rows[0]) >= 10 and {"instrument_type", "governance_flag"} <= set(
        table_columns(conn, "security_master")
    )
    if len(rows[0]) >= 10 and not profile:
        rows = [row[:8] for row in rows]
    if profile:
        sql = (
            "INSERT INTO security_master "
            "(symbol, ts_code, name, name_en, market, asset_type, source, updated_at, "
            "instrument_type, governance_flag) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
        )
        columns = (
            "symbol",
            "name",
            "name_en",
            "market",
            "asset_type",
            "source",
            "updated_at",
            "instrument_type",
            "governance_flag",
        )
    else:
        sql = (
            "INSERT INTO security_master "
            "(symbol, ts_code, name, name_en, market, asset_type, source, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
        )
        columns = (
            "symbol",
            "name",
            "name_en",
            "market",
            "asset_type",
            "source",
            "updated_at",
        )
    if _is_mysql_conn(conn):
        sql += "ON DUPLICATE KEY UPDATE " + ", ".join(
            f"{c}=VALUES({c})" for c in columns
        )
    else:
        sql += "ON CONFLICT(ts_code) DO UPDATE SET " + ", ".join(
            f"{c}=excluded.{c}" for c in columns
        )
    conn.executemany(sql, rows)
    conn.commit()


def _flush_master(conn, batch, stats):
    if not batch:
        return
    _upsert_batch(conn, batch)
    for row in batch:
        stats[row[5]] += 1
    batch.clear()


def _sync_from_instruments(client, conn, kinds, stats) -> None:
    """主路径。第一页都拿不到时抛 MasterUnavailable，调用方整段降级。

    已经写入过一页之后再失败，只记错误，不再改打 Tushare basic。
    """
    queries = master_queries(kinds)
    headers = fin_data_headers() or None
    seen_success = False
    for query in queries:
        offset = 0
        previous_first = None
        while True:
            params = {"limit": PAGE_LIMIT, "offset": offset, **query}
            batch = []
            count = 0
            first_key = None
            try:
                for row in _stream_items(client, INSTRUMENTS_PATH, params, headers=headers):
                    count += 1
                    if count == 1 and isinstance(row, dict):
                        first_key = (row.get("market"), row.get("code") or row.get("symbol"))
                        if offset and first_key == previous_first:
                            raise ValueError("instruments API ignored pagination offset")
                    item = master_tuple(row, time.time()) if isinstance(row, dict) else None
                    if item is None:
                        continue
                    if kinds is not None and item[5] not in kinds:
                        continue
                    batch.append(item)
                    if len(batch) == BATCH_SIZE:
                        _flush_master(conn, batch, stats)
                _flush_master(conn, batch, stats)
            except Exception as exc:  # noqa: BLE001 - 区分「入口不可用」和「翻页中断」
                conn.rollback()
                if not seen_success and offset == 0 and count == 0:
                    raise MasterUnavailable(str(exc)) from exc
                stats["errors"]["instruments"] = str(exc)
                logger.warning("instrument master page failed after data was stored: %s", exc)
                stats["source"] = "core_instruments"
                return
            seen_success = True
            previous_first = first_key
            if count < PAGE_LIMIT:
                break
            offset += count
            if offset > 200000:
                stats["errors"]["instruments"] = "pagination exceeded 200000 rows"
                stats["source"] = "core_instruments"
                return
    stats["source"] = "core_instruments"


def select_open_basic_rows(kind: str, rows: list) -> list:
    """开放库不能按 list_status 或 market 查询，全量之后再滤。"""
    selected = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        if kind == "stock" and str(row.get("list_status") or "").upper() in {"D", "P"}:
            continue
        if kind == "fund" and str(row.get("market") or "") != "E":
            continue
        selected.append(row)
    return selected


def _sync_open_basic(conn, kind, stats) -> None:
    """A 股和场内基金主数据走开放库游标。半截结果不入库。"""
    dataset_id = "stock_basic" if kind == "stock" else "fund_basic"
    try:
        rows = fetch_all_rows(dataset_id)
    except OpenFinanceDbError as exc:
        stats["errors"][kind] = str(exc)
        logger.warning("open %s sync failed: %s", dataset_id, exc)
        return
    selected = select_open_basic_rows(kind, rows)
    batch = []
    source = f"open_financedb/{dataset_id}"
    try:
        for row in selected:
            item = _map_row(row, kind, time.time(), source=source)
            if item is None:
                continue
            batch.append(item)
            if len(batch) == BATCH_SIZE:
                _upsert_batch(conn, batch)
                stats[kind] += len(batch)
                batch.clear()
        if batch:
            _upsert_batch(conn, batch)
            stats[kind] += len(batch)
    except Exception as exc:  # noqa: BLE001 - isolate source failures
        conn.rollback()
        stats["errors"][kind] = str(exc)
        logger.warning("security master sync failed for %s: %s", kind, exc)


def _sync_from_tushare_basic(client, conn, kinds, stats) -> None:
    """主表 API 不可用时的整段降级。A 股和基金走开放库，港股美股仍走 fin-data。"""
    headers = fin_data_headers() or None
    for kind, limit in (
        ("stock", 15000),
        ("hk", 15000),
        ("us", 500),
        ("fund", 15000),
    ):
        if kinds is not None and kind not in kinds:
            continue
        if kind in {"stock", "fund"}:
            _sync_open_basic(conn, kind, stats)
            continue
        path = f"/api/v1/findata/{kind}/basic"
        batch = []
        offset = 0
        previous_first = None
        try:
            while True:
                params = {"limit": limit}
                if kind == "us":
                    params.update(offset=offset, page_limit=limit)
                count = 0
                for row in _stream_items(client, path, params, headers=headers):
                    count += 1
                    if kind == "us" and count == 1 and isinstance(row, dict):
                        first = row.get("ts_code") or row.get("symbol")
                        if first and offset and first == previous_first:
                            raise ValueError(f"{kind}/basic ignored pagination offset")
                        previous_first = first
                    item = _map_row(row, kind, time.time())
                    if item is None:
                        continue
                    batch.append(item)
                    if len(batch) == BATCH_SIZE:
                        _upsert_batch(conn, batch)
                        stats[kind] += len(batch)
                        batch.clear()
                if batch:
                    _upsert_batch(conn, batch)
                    stats[kind] += len(batch)
                    batch.clear()
                if kind != "us" or count < limit:
                    break
                offset += count
        except Exception as exc:  # noqa: BLE001 - isolate source failures
            conn.rollback()
            stats["errors"][kind] = str(exc)
            logger.warning("security master sync failed for %s: %s", kind, exc)


def sync_security_master(conn, *, kinds=None):
    """优先灌 ``/api/v1/instruments``，每批最多 500 行。

    主表默认列表已经排除 quarantine，这里不再加 ``active_only``。美股按 offset
    翻页，直到短页。主表第一次请求失败（网络或 401/403/404/408/429/5xx）才整段
    改走 ``/api/v1/findata/*/basic``。200 的空列表不降级。

    调用方持有连接。某个源失败时，已提交的批次保留，其它市场继续。
    ``kinds`` 可限制家族，不含的家族不动。
    """
    stats = {"stock": 0, "hk": 0, "us": 0, "fund": 0, "errors": {}}
    if kinds is None or "metal" in kinds:
        _upsert_batch(
            conn,
            [
                (
                    code,
                    code,
                    names[0],
                    names[1],
                    "GLOBAL",
                    "metal",
                    "fixed:precious-metals",
                    time.time(),
                )
                for code, names in METALS.items()
            ],
        )
        stats["metal"] = len(METALS)
    headers = fin_data_headers() or None
    with httpx.Client(
        base_url=config.FIN_DATA_BASE_URL.rstrip("/"),
        timeout=60,
        headers=headers,
    ) as client:
        try:
            _sync_from_instruments(client, conn, kinds, stats)
        except MasterUnavailable as exc:
            logger.warning(
                "instruments API unavailable (%s); falling back to tushare */basic",
                exc,
            )
            stats["source"] = "tushare_basic"
            _sync_from_tushare_basic(client, conn, kinds, stats)
    return stats


def trigger_security_master_sync():
    """Single background worker per process, with a cooldown after failure."""
    global _sync_running
    with _sync_lock:
        if _sync_running or time.monotonic() < _retry_after:
            return
        _sync_running = True

    def run():
        global _sync_running, _retry_after
        try:
            with get_conn() as conn:
                sync_security_master(conn)
        except Exception:
            logger.exception("security master background sync failed")
        finally:
            with _sync_lock:
                _sync_running = False
                _retry_after = time.monotonic() + 60

    try:
        threading.Thread(target=run, name="security-master-sync", daemon=True).start()
    except Exception:
        with _sync_lock:
            _sync_running = False
        logger.exception("cannot start security master sync")


def search_security_master(q, limit):
    """None means unavailable; [] means a ready catalog with no matches."""
    try:
        with get_conn() as conn:
            if conn.execute("SELECT 1 FROM security_master LIMIT 1").fetchone() is None:
                trigger_security_master_sync()
                return None
            exact = q.lower()
            escaped = exact.replace("!", "!!").replace("%", "!%").replace("_", "!_")
            prefix, contains = escaped + "%", "%" + escaped + "%"
            rows = conn.execute(
                "SELECT symbol, ts_code, name, market, asset_type AS type "
                "FROM security_master WHERE "
                "LOWER(symbol) LIKE ? ESCAPE '!' OR LOWER(ts_code) LIKE ? ESCAPE '!' "
                "OR LOWER(name) LIKE ? ESCAPE '!' OR LOWER(name_en) LIKE ? ESCAPE '!' "
                "ORDER BY CASE WHEN LOWER(symbol) = ? OR LOWER(ts_code) = ? THEN 0 "
                "WHEN LOWER(symbol) LIKE ? ESCAPE '!' OR LOWER(ts_code) LIKE ? ESCAPE '!' THEN 1 "
                "WHEN LOWER(name) LIKE ? ESCAPE '!' OR LOWER(name_en) LIKE ? ESCAPE '!' THEN 2 "
                "ELSE 3 END, ts_code ASC LIMIT ?",
                (
                    prefix,
                    prefix,
                    contains,
                    contains,
                    exact,
                    exact,
                    prefix,
                    prefix,
                    prefix,
                    prefix,
                    limit,
                ),
            ).fetchall()
            return [dict(row) for row in rows]
    except Exception:
        logger.warning(
            "security master lookup unavailable; using upstream fallback", exc_info=True
        )
        return None
