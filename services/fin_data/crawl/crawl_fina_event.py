"""Tushare 分红、回购、限售股解禁的每日增量采集。

表结构由 ``migrations/`` 管理，本脚本不执行 DDL。增量从各表最新
``ann_date`` 的次日补到目标日。``share_float`` 的 ``start_date/end_date``
是解禁日而不是公告日，宽窗口再加 offset 会超过 Tushare 的 100000 上限；
因此按 ``ann_date`` 逐日拉。单次调度默认最多补 14 天，一次补齐用
``--max-days 0``。

用法（在 ``services/fin_data`` 下）：

    python3 crawl/crawl_fina_event.py --dry-run --max-days 0
    python3 crawl/crawl_fina_event.py --max-days 0
    python3 crawl/crawl_fina_event.py --date 20260901

重复执行通过业务键 upsert，避免重复行。
"""

from __future__ import annotations

import argparse
import json
import logging
import math
from datetime import date, datetime, timedelta, timezone
from typing import Any

try:  # 支持直跑脚本与 ``import crawl.crawl_fina_event``。
    import _repo_root  # type: ignore
except ModuleNotFoundError:  # pragma: no cover - 仅包导入路径需要
    from crawl import _repo_root  # type: ignore  # noqa: F401

from core.db import get_connection
from routes.tushare.routes_util import call as _tushare_call
from routes.tushare.routes_util import df_to_records as _df_to_records

LOGGER = logging.getLogger("crawl_fina_event")
BEIJING_TZ = timezone(timedelta(hours=8))
UPSERT_BATCH_SIZE = 500
DEFAULT_PAGE_SIZE = 2000
MAX_PAGES = 100
# Tushare 拒绝 offset>=100000。单日公告量远小于这个值；宽窗口才撞上。
TUSHARE_MAX_OFFSET = 100_000
# 调度每次只补这么多天，避免 7 个月缺口一次打满 1800s 超时。0 = 不封顶。
SHARE_FLOAT_CATCHUP_DAYS = 14

EVENT_APIS = ("dividend", "repurchase", "share_float")
EVENT_TABLES = {
    "dividend": "fina_dividend",
    "repurchase": "fina_repurchase",
    "share_float": "fina_share_float",
}
EVENT_DB_COLUMNS = {
    "dividend": (
        "ts_code",
        "end_date",
        "ann_date",
        "record_date",
        "ex_date",
        "imp_ann_date",
        "pay_date",
        "div_proc",
        "cash_div",
        "cash_div_tax",
        "stk_div",
        "div_listdate",
        "base_share",
        "raw_json",
        "collected_at",
    ),
    "repurchase": (
        "ts_code",
        "ann_date",
        "end_date",
        "exp_date",
        "proc",
        "progress",
        "vol",
        "amount",
        "price",
        "high_limit",
        "low_limit",
        "completion_date",
        "raw_json",
        "collected_at",
    ),
    "share_float": (
        "ts_code",
        "float_date",
        "ann_date",
        "float_share",
        "float_ratio",
        "holder_name",
        "share_type",
        "raw_json",
        "collected_at",
    ),
}
EVENT_KEY_COLUMNS = {
    "dividend": ("ts_code", "end_date", "ann_date"),
    "repurchase": ("ts_code", "ann_date"),
    "share_float": ("ts_code", "float_date"),
}


def _scalar(value: Any) -> Any:
    if value is None or type(value).__name__ in {"NAType", "NaTType"}:
        return None
    item = getattr(value, "item", None)
    if callable(item):
        try:
            value = item()
        except (TypeError, ValueError):
            pass
    if isinstance(value, float) and math.isnan(value):
        return None
    return value


def _text(value: Any) -> str | None:
    value = _scalar(value)
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _pick(row: dict[str, Any], *names: str) -> Any:
    for name in names:
        value = _scalar(row.get(name))
        if value is not None and value != "":
            return value
    return None


def _as_float(value: Any) -> float | None:
    value = _scalar(value)
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _compact_date(value: Any) -> str | None:
    value = _scalar(value)
    if value is None or value == "":
        return None
    if isinstance(value, (datetime, date)):
        return value.strftime("%Y%m%d")
    digits = "".join(ch for ch in str(value).strip() if ch.isdigit())
    if len(digits) < 8:
        return None
    compact = digits[:8]
    try:
        date(
            int(compact[:4]),
            int(compact[4:6]),
            int(compact[6:8]),
        )
    except ValueError:
        return None
    return compact


def _iso_date(value: Any) -> str | None:
    compact = _compact_date(value)
    if compact is None:
        return None
    return f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}"


def _date_key(value: date | datetime | str | None) -> str:
    compact = _compact_date(value)
    if compact is None:
        raise ValueError(f"日期格式必须是 YYYYMMDD 或 YYYY-MM-DD: {value!r}")
    return compact


def _today_key() -> str:
    return datetime.now(BEIJING_TZ).strftime("%Y%m%d")


def _now_collected_at() -> str:
    return datetime.now(BEIJING_TZ).strftime("%Y-%m-%d %H:%M:%S")


def _raw_json(row: dict[str, Any]) -> str:
    return json.dumps(row, ensure_ascii=False, default=str, separators=(",", ":"))


def _records(items: Any) -> list[dict[str, Any]]:
    return [row for row in _df_to_records(items) if isinstance(row, dict)]


def _normalise_event(
    event_type: str, row: dict[str, Any], collected_at: str
) -> dict[str, Any] | None:
    ts_code = _text(_pick(row, "ts_code", "code"))
    if not ts_code:
        return None

    if event_type == "dividend":
        end_date = _iso_date(_pick(row, "end_date", "period"))
        ann_date = _iso_date(row.get("ann_date"))
        if not end_date or not ann_date:
            return None
        return {
            "ts_code": ts_code,
            "end_date": end_date,
            "ann_date": ann_date,
            "record_date": _iso_date(row.get("record_date")),
            "ex_date": _iso_date(row.get("ex_date")),
            "imp_ann_date": _iso_date(row.get("imp_ann_date")),
            "pay_date": _iso_date(row.get("pay_date")),
            "div_proc": _text(row.get("div_proc")),
            "cash_div": _as_float(row.get("cash_div")),
            "cash_div_tax": _as_float(row.get("cash_div_tax")),
            "stk_div": _as_float(row.get("stk_div")),
            "div_listdate": _iso_date(row.get("div_listdate")),
            "base_share": _as_float(row.get("base_share")),
            "raw_json": _raw_json(row),
            "collected_at": collected_at,
        }

    if event_type == "repurchase":
        ann_date = _iso_date(row.get("ann_date"))
        if not ann_date:
            return None
        return {
            "ts_code": ts_code,
            "ann_date": ann_date,
            "end_date": _iso_date(row.get("end_date")),
            "exp_date": _iso_date(row.get("exp_date")),
            "proc": _text(row.get("proc")),
            "progress": _text(_pick(row, "progress", "proc")),
            "vol": _as_float(row.get("vol")),
            "amount": _as_float(row.get("amount")),
            "price": _as_float(_pick(row, "price", "avg_price")),
            "high_limit": _as_float(row.get("high_limit")),
            "low_limit": _as_float(row.get("low_limit")),
            "completion_date": _iso_date(_pick(row, "completion_date", "finish_date")),
            "raw_json": _raw_json(row),
            "collected_at": collected_at,
        }

    if event_type == "share_float":
        float_date = _iso_date(row.get("float_date"))
        if not float_date:
            return None
        return {
            "ts_code": ts_code,
            "float_date": float_date,
            "ann_date": _iso_date(row.get("ann_date")),
            "float_share": _as_float(row.get("float_share")),
            "float_ratio": _as_float(row.get("float_ratio")),
            "holder_name": _text(row.get("holder_name")),
            "share_type": _text(row.get("share_type")),
            "raw_json": _raw_json(row),
            "collected_at": collected_at,
        }

    raise ValueError(f"unsupported event type: {event_type}")


def _upsert_sql(event_type: str) -> str:
    columns = EVENT_DB_COLUMNS[event_type]
    keys = set(EVENT_KEY_COLUMNS[event_type])
    column_sql = ", ".join(columns)
    placeholders = ", ".join(["?"] * len(columns))
    updates = ", ".join(
        f"{column} = excluded.{column}" for column in columns if column not in keys
    )
    table = EVENT_TABLES[event_type]
    key_sql = ", ".join(EVENT_KEY_COLUMNS[event_type])
    return (
        f"INSERT INTO {table} ({column_sql}) VALUES ({placeholders}) "
        f"ON CONFLICT ({key_sql}) DO UPDATE SET {updates}"
    )


def persist_event_items(
    event_type: str,
    items: Any,
    *,
    conn: Any = None,
    db_path: str | None = None,
) -> int:
    """将一个事件接口的原始行幂等写入对应本地表。"""
    if event_type not in EVENT_APIS:
        raise ValueError(f"unsupported event type: {event_type}")
    collected_at = _now_collected_at()
    mapped = [
        mapped
        for item in _records(items)
        for mapped in [_normalise_event(event_type, item, collected_at)]
        if mapped is not None
    ]
    if not mapped:
        return 0

    columns = EVENT_DB_COLUMNS[event_type]
    owned = conn is None
    connection = conn or get_connection(db_path)
    try:
        cursor = connection.cursor()
        sql = _upsert_sql(event_type)
        for start in range(0, len(mapped), UPSERT_BATCH_SIZE):
            chunk = mapped[start : start + UPSERT_BATCH_SIZE]
            cursor.executemany(
                sql, [tuple(row[column] for column in columns) for row in chunk]
            )
        connection.commit()
        return len(mapped)
    except Exception:
        connection.rollback()
        raise
    finally:
        if owned:
            connection.close()


def latest_ann_date(event_type: str, db_path: str | None = None) -> str | None:
    """返回本地事件表最新公告日（YYYYMMDD）；表必须由 migration 预先建立。"""
    if event_type not in EVENT_APIS:
        raise ValueError(f"unsupported event type: {event_type}")
    connection = get_connection(db_path)
    try:
        row = connection.execute(
            f"SELECT MAX(ann_date) AS ann_date FROM {EVENT_TABLES[event_type]}"
        ).fetchone()
        if not row:
            return None
        value = row["ann_date"] if isinstance(row, dict) else row[0]
        return _compact_date(value)
    finally:
        connection.close()


def fetch_event_page(
    event_type: str,
    *,
    start_date: str | None = None,
    end_date: str | None = None,
    ann_date: str | None = None,
    offset: int = 0,
    page_size: int = DEFAULT_PAGE_SIZE,
) -> list[dict[str, Any]]:
    if event_type not in EVENT_APIS:
        raise ValueError(f"unsupported event type: {event_type}")
    kwargs: dict[str, Any] = {"limit": page_size}
    if offset:
        kwargs["offset"] = offset
    if ann_date:
        kwargs["ann_date"] = ann_date
    else:
        if start_date:
            kwargs["start_date"] = start_date
        if end_date:
            kwargs["end_date"] = end_date
    return _records(_tushare_call(event_type, **kwargs))


def fetch_event_pages(
    event_type: str,
    *,
    start_date: str | None = None,
    end_date: str | None = None,
    ann_date: str | None = None,
    page_size: int = DEFAULT_PAGE_SIZE,
) -> list[dict[str, Any]]:
    page_size = max(1, min(int(page_size), 5000))
    rows: list[dict[str, Any]] = []
    offset = 0
    for _ in range(MAX_PAGES):
        if offset >= TUSHARE_MAX_OFFSET:
            raise RuntimeError(
                f"{event_type} offset {offset} exceeds Tushare limit "
                f"{TUSHARE_MAX_OFFSET}; query a narrower ann_date window"
            )
        page = fetch_event_page(
            event_type,
            start_date=start_date,
            end_date=end_date,
            ann_date=ann_date,
            offset=offset,
            page_size=page_size,
        )
        rows.extend(page)
        if len(page) < page_size:
            break
        offset += len(page)
    else:
        LOGGER.warning("%s 分页达到 MAX_PAGES=%s，停止继续拉取", event_type, MAX_PAGES)
    return rows


def _date_range(start_key: str, end_key: str):
    start = date(
        int(start_key[:4]),
        int(start_key[4:6]),
        int(start_key[6:8]),
    )
    end = date(
        int(end_key[:4]),
        int(end_key[4:6]),
        int(end_key[6:8]),
    )
    while start <= end:
        yield start.strftime("%Y%m%d")
        start += timedelta(days=1)


def _next_date_key(key: str) -> str:
    current = date(
        int(key[:4]),
        int(key[4:6]),
        int(key[6:8]),
    )
    return (current + timedelta(days=1)).strftime("%Y%m%d")


def _window_end(start_key: str, target_key: str, max_days: int) -> str:
    """max_days<=0 表示一直补到 target_key。"""
    if start_key > target_key or max_days <= 0:
        return target_key
    start = date(int(start_key[:4]), int(start_key[4:6]), int(start_key[6:8]))
    cap = (start + timedelta(days=max_days - 1)).strftime("%Y%m%d")
    return cap if cap < target_key else target_key


def _catchup_cap(event_type: str, max_days: int | None) -> int:
    """None：仅 share_float 默认封顶。0：全部不封顶。正数：公告日窗口共用这个上限。"""
    if max_days is None:
        return SHARE_FLOAT_CATCHUP_DAYS if event_type == "share_float" else 0
    return max_days


def _pull_ann_dates(
    event_type: str,
    start_key: str,
    target_key: str,
    *,
    db_path: str | None,
    page_size: int,
    dry_run: bool,
    max_days: int,
) -> dict[str, Any]:
    """按 ann_date 逐日拉。封顶窗口整段 0 行时继续下一段，避免空窗卡死水位。"""
    fetched = 0
    written = 0
    planned: list[str] = []
    cursor = start_key
    windows = 0
    while cursor <= target_key and windows < 40:
        windows += 1
        end_key = _window_end(cursor, target_key, max_days)
        window_written = 0
        for day_key in _date_range(cursor, end_key):
            planned.append(day_key)
            if dry_run:
                continue
            rows = fetch_event_pages(event_type, ann_date=day_key, page_size=page_size)
            fetched += len(rows)
            count = persist_event_items(event_type, rows, db_path=db_path)
            written += count
            window_written += count
        # dry-run 只展示第一段。有写入、已到目标日、或不封顶时停。
        if dry_run or max_days <= 0 or end_key >= target_key or window_written > 0:
            break
        cursor = _next_date_key(end_key)
    full_days = (
        sum(1 for _ in _date_range(start_key, target_key))
        if start_key <= target_key
        else 0
    )
    return {
        "planned_dates": planned,
        "planned_days": len(planned),
        "remaining_days": full_days,
        "fetched": fetched,
        "written": written,
        "end_date": planned[-1] if planned else target_key,
        "capped": bool(planned) and planned[-1] < target_key,
    }


def run_incremental(
    ann_date: date | datetime | str | None = None,
    *,
    db_path: str | None = None,
    page_size: int = DEFAULT_PAGE_SIZE,
    max_days: int | None = None,
    dry_run: bool = False,
) -> dict[str, Any]:
    """按各表最新 ann_date 之后抓取。

    dividend / share_float 用 ann_date 逐日窗口。share_float 不能用
    start_date/end_date：那两个参数是解禁日，宽窗口会把 offset 打过 100000。
    空表只抓目标日。dry_run 只读本地水位并打印计划，不请求 Tushare、不写库。
    """
    target_key = _date_key(ann_date or _today_key())
    summary: dict[str, Any] = {
        "mode": "incremental",
        "ann_date": target_key,
        "dry_run": dry_run,
        "events": {},
    }
    for event_type in EVENT_APIS:
        latest = latest_ann_date(event_type, db_path)
        start_key = _next_date_key(latest) if latest else target_key
        cap = _catchup_cap(event_type, max_days)
        fetched = 0
        written = 0
        planned_days = 0
        end_key = target_key
        capped = False
        remaining_days = 0
        if start_key <= target_key and event_type in {"dividend", "share_float"}:
            pulled = _pull_ann_dates(
                event_type,
                start_key,
                target_key,
                db_path=db_path,
                page_size=page_size,
                dry_run=dry_run,
                max_days=cap,
            )
            fetched = pulled["fetched"]
            written = pulled["written"]
            planned_days = pulled["planned_days"]
            end_key = pulled["end_date"]
            capped = pulled["capped"]
            remaining_days = pulled["remaining_days"]
        elif start_key <= target_key:
            end_key = target_key
            planned_days = 1
            remaining_days = 1
            if not dry_run:
                rows = fetch_event_pages(
                    event_type,
                    start_date=start_key,
                    end_date=target_key,
                    page_size=page_size,
                )
                fetched = len(rows)
                written = persist_event_items(event_type, rows, db_path=db_path)
        summary["events"][event_type] = {
            "latest_ann_date_before": latest,
            "start_date": start_key,
            "end_date": end_key,
            "planned_days": planned_days,
            "remaining_days": remaining_days,
            "capped": capped,
            "fetched": fetched,
            "written": written,
            "dry_run": dry_run,
        }
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Tushare 财务事件每日增量采集")
    parser.add_argument(
        "--backfill",
        action="store_true",
        help="已禁用：事件类不回刷历史，历史查询请走 Tushare 透传",
    )
    parser.add_argument("--date", help="公告增量日 YYYYMMDD；默认北京时间当天")
    parser.add_argument("--db-path", default=None, help="可选 SQLite 路径（测试/本地）")
    parser.add_argument("--page-size", type=int, default=DEFAULT_PAGE_SIZE)
    parser.add_argument(
        "--max-days",
        type=int,
        default=None,
        help=(
            "公告日窗口单次最多补的日历天数。"
            f"默认仅 share_float 封顶 {SHARE_FLOAT_CATCHUP_DAYS} 天；"
            "0 表示从最新 ann_date 一直补到目标日"
        ),
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="只读本地水位并打印将要补的日期窗口，不请求 Tushare、不写库",
    )
    args = parser.parse_args(argv)
    if args.backfill:
        parser.error(
            "事件类只支持每日增量；不支持 --backfill，历史查询请走 Tushare 透传"
        )
    if args.page_size <= 0:
        parser.error("--page-size 必须为正整数")
    if args.max_days is not None and args.max_days < 0:
        parser.error("--max-days 不能为负；0 表示不封顶")

    try:
        summary = run_incremental(
            args.date,
            db_path=args.db_path,
            page_size=args.page_size,
            max_days=args.max_days,
            dry_run=args.dry_run,
        )
    except Exception as exc:  # pragma: no cover - CLI 错误由日志/退出码覆盖
        LOGGER.exception("fina event crawl failed")
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        return 1
    print(json.dumps({"ok": True, **summary}, ensure_ascii=False, default=str))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
