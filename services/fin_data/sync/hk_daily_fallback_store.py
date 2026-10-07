"""把备用源日线写进现有港股日线表，且不覆盖已经在库里的行。

``mirror_hk_daily`` 原来没有 ``source``。这里补上这一列：东财写
``eastmoney``，腾讯写 ``tencent``。Tushare 的 ``INSERT OR REPLACE`` 不带
这一列，之后同一主键再被 Tushare 整行替换时，``source`` 会回到 NULL。
canonical ``market_daily_kline.source`` 用同样的名字，类型仍由
``core_instruments`` 决定，这里不改 ``instrument_type``。

已有 ``(ts_code, trade_date)`` —— mirror 或 canonical 任一处 —— 整行跳过。
腾讯缺的成交额保持 NULL。
"""

from __future__ import annotations

from collections import defaultdict
from typing import Any, Callable, Mapping, Sequence

from clients.hk_daily_fallback import SOURCE_EASTMONEY, SOURCE_TENCENT

MIRROR_TABLE = "mirror_hk_daily"
SOURCE_COLUMN = "source"
FALLBACK_SOURCES = frozenset({SOURCE_EASTMONEY, SOURCE_TENCENT})
_INSERT_COLUMNS = (
    "ts_code",
    "trade_date",
    "open",
    "high",
    "low",
    "close",
    "pre_close",
    "change",
    "pct_chg",
    "vol",
    "amount",
    "source",
)


def _compact(value: Any) -> str:
    digits = "".join(ch for ch in str(value or "") if ch.isdigit())
    if len(digits) < 8:
        raise ValueError(f"invalid date: {value!r}")
    return digits[:8]


def _cell(row: Any, key: str, index: int) -> Any:
    try:
        keys = row.keys() if hasattr(row, "keys") else None
    except Exception:  # noqa: BLE001
        keys = None
    if keys is not None and key in keys:
        return row[key]
    if isinstance(row, dict):
        return row.get(key)
    return row[index]


def _rollback(conn: Any) -> None:
    try:
        conn.rollback()
    except Exception:  # noqa: BLE001
        pass


def _table_readable(conn: Any, table: str) -> bool:
    try:
        conn.cursor().execute(f"SELECT 1 FROM `{table}` LIMIT 0")
        return True
    except Exception:  # noqa: BLE001
        _rollback(conn)
        return False


def ensure_mirror_source_column(conn: Any) -> None:
    """已有库补 ``source``。新库的 DDL 里已经有这一列。"""

    cur = conn.cursor()
    try:
        cur.execute(f"SELECT `{SOURCE_COLUMN}` FROM `{MIRROR_TABLE}` LIMIT 0")
        return
    except Exception:  # noqa: BLE001 - 缺列才 ALTER
        _rollback(conn)
    cur = conn.cursor()
    try:
        cur.execute(f"ALTER TABLE `{MIRROR_TABLE}` ADD COLUMN `{SOURCE_COLUMN}` TEXT")
    except Exception as exc:  # noqa: BLE001 - 并发补列时另一边已经加上
        message = str(exc).lower()
        if "duplicate" in message or "1060" in message:
            _rollback(conn)
            return
        raise


def _chunks(values: Sequence[str], size: int) -> list[list[str]]:
    return [list(values[offset : offset + size]) for offset in range(0, len(values), size)]


def _mirror_present(conn: Any, rows: Sequence[Mapping[str, Any]]) -> set[tuple[str, str]]:
    codes = sorted({str(row["ts_code"]) for row in rows})
    days = sorted({_compact(row["trade_date"]) for row in rows})
    forms: list[str] = []
    for day in days:
        forms.append(day)
        forms.append(f"{day[:4]}-{day[4:6]}-{day[6:8]}")
    found: set[tuple[str, str]] = set()
    if not codes or not forms:
        return found
    cur = conn.cursor()
    day_sql = ",".join(["%s"] * len(forms))
    for part in _chunks(codes, 200):
        code_sql = ",".join(["%s"] * len(part))
        cur.execute(
            "SELECT `ts_code` AS ts_code, `trade_date` AS trade_date "
            f"FROM `{MIRROR_TABLE}` "
            f"WHERE `ts_code` IN ({code_sql}) AND `trade_date` IN ({day_sql})",
            [*part, *forms],
        )
        for item in cur.fetchall():
            found.add((str(_cell(item, "ts_code", 0)).strip(), _compact(_cell(item, "trade_date", 1))))
    return found


def _canonical_present(conn: Any, rows: Sequence[Mapping[str, Any]]) -> set[tuple[str, str]]:
    if not _table_readable(conn, "market_daily_kline"):
        return set()
    if not _table_readable(conn, "core_instruments"):
        return set()
    codes = sorted({str(row["ts_code"]) for row in rows})
    days = sorted({_compact(row["trade_date"]) for row in rows})
    found: set[tuple[str, str]] = set()
    if not codes or not days:
        return found
    cur = conn.cursor()
    day_sql = ",".join(["%s"] * len(days))
    for part in _chunks(codes, 200):
        code_sql = ",".join(["%s"] * len(part))
        cur.execute(
            "SELECT i.`symbol` AS symbol, t.`trade_date` AS trade_date "
            "FROM `market_daily_kline` t "
            "JOIN `core_instruments` i ON i.`id`=t.`instrument_id` "
            f"WHERE i.`symbol` IN ({code_sql}) "
            "AND REPLACE(COALESCE(t.`trade_date`,''), '-', '') "
            f"IN ({day_sql})",
            [*part, *days],
        )
        for item in cur.fetchall():
            found.add(
                (
                    str(_cell(item, "symbol", 0)).strip(),
                    _compact(_cell(item, "trade_date", 1)),
                )
            )
    return found


def _normalize(row: Mapping[str, Any]) -> dict[str, Any]:
    source = str(row.get("source") or "").strip()
    if source not in FALLBACK_SOURCES:
        raise ValueError(f"fallback source must be eastmoney or tencent, got {source!r}")
    item = {column: row.get(column) for column in _INSERT_COLUMNS}
    item["ts_code"] = str(row["ts_code"]).strip()
    item["trade_date"] = _compact(row["trade_date"])
    item["source"] = source
    return item


def write_hk_daily_if_absent(
    rows: Sequence[Mapping[str, Any]],
    *,
    connection_factory: Callable[[], Any] | None = None,
) -> dict[str, Any]:
    """只插入缺失主键。返回 mirror 新行数；已有行记在 ``skipped_existing``。"""

    from core.db_connection import get_connection
    from sync.canonical_sink import write_canonical_rows

    normalized = [_normalize(row) for row in rows]
    if not normalized:
        return {
            "mirror_written": 0,
            "skipped_existing": 0,
            "canonical_written": 0,
            "canonical_status": "ok",
        }
    conn = (connection_factory or get_connection)()
    try:
        ensure_mirror_source_column(conn)
        occupied = _mirror_present(conn, normalized) | _canonical_present(conn, normalized)
        pending = [
            row
            for row in normalized
            if (row["ts_code"], row["trade_date"]) not in occupied
        ]
        skipped = len(normalized) - len(pending)
        if not pending:
            conn.commit()
            return {
                "mirror_written": 0,
                "skipped_existing": skipped,
                "canonical_written": 0,
                "canonical_status": "ok",
            }
        columns = _INSERT_COLUMNS
        column_sql = ", ".join(f"`{column}`" for column in columns)
        placeholders = ", ".join(["%s"] * len(columns))
        sql = (
            f"INSERT OR IGNORE INTO `{MIRROR_TABLE}` ({column_sql}) "
            f"VALUES ({placeholders})"
        )
        conn.cursor().executemany(
            sql, [tuple(row[column] for column in columns) for row in pending]
        )
        canonical_written = 0
        statuses: list[str] = []
        grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in pending:
            grouped[str(row["source"])].append(row)
        for source, part in grouped.items():
            result = write_canonical_rows(
                "hk_daily",
                part,
                conn=conn,
                mirror_table=MIRROR_TABLE,
                lineage_source=source,
            )
            canonical_written += int(result.written)
            statuses.append(result.status)
        conn.commit()
        if any(status == "failed" for status in statuses):
            canonical_status = "failed"
        elif any(status == "partial" for status in statuses):
            canonical_status = "partial"
        else:
            canonical_status = "ok"
        return {
            "mirror_written": len(pending),
            "skipped_existing": skipped,
            "canonical_written": canonical_written,
            "canonical_status": canonical_status,
        }
    except Exception:
        _rollback(conn)
        raise
    finally:
        conn.close()
