#!/usr/bin/env python3
"""按年导入 US、HK、BJ 全自然日交易日历，默认覆盖 2010 至 2027 年。

BJ 复用 SSE 日历：北交所与沪深交易日一致，Tushare 不支持 BSE。
每年独立提交；缺日、重复日期或非法数据不入库，已提交年份可幂等重跑。
更新数按写入前已存在的日期统计（含值未变化的记录），不使用 MySQL 影响行数。
dry-run 不连接数据库，逐年展示上游实际返回数量并报告完整性缺口。
"""

from __future__ import annotations

import argparse
import calendar
import sys
from collections.abc import Callable
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any

SERVICE_ROOT = Path(__file__).resolve().parents[1]
if str(SERVICE_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVICE_ROOT))

from clients.tushare_client_pool import call as ts
from core.db_connection import get_connection

SOURCES = {"US": "us_tradecal", "HK": "hk_tradecal", "BJ": "trade_cal"}
UPSERT_SQL = """
INSERT INTO core_trade_calendar (market, trade_date, is_trade_day, holiday_name)
VALUES (%s, %s, %s, %s)
ON DUPLICATE KEY UPDATE is_trade_day=VALUES(is_trade_day)
"""
CalendarRow = tuple[str, date, int, None]


@dataclass
class Summary:
    """单个市场的累计处理结果。"""

    total: int = 0
    open_days: int = 0
    inserted: int = 0
    updated: int = 0
    first: date | None = None
    last: date | None = None

    def add(self, rows: list[CalendarRow], inserted: int, updated: int) -> None:
        self.total += len(rows)
        self.open_days += sum(row[2] for row in rows)
        self.inserted += inserted
        self.updated += updated
        if rows:
            self.first = min(self.first or rows[0][1], rows[0][1])
            self.last = max(self.last or rows[-1][1], rows[-1][1])


def fetch_year(market: str, year: int, fetch: Callable[..., Any]) -> list[CalendarRow]:
    """请求一个自然年并规范日期和开市标记，不补造上游缺失的日期。"""
    params = {"start_date": f"{year:04d}0101", "end_date": f"{year:04d}1231"}
    if market == "BJ":
        params["exchange"] = "SSE"
    try:
        frame = fetch(SOURCES[market], **params)
    except Exception as exc:  # noqa: BLE001 -- 统一第三方异常并隐藏敏感正文
        # 不回显第三方异常正文，避免连接信息或凭据进入终端。
        raise RuntimeError(
            f"上游 {SOURCES[market]} 请求失败（{type(exc).__name__}），请检查连接、权限或限频"
        ) from None
    if frame is None:
        raise ValueError("上游未返回 DataFrame")
    if frame.empty:
        return []
    if not {"cal_date", "is_open"}.issubset(frame.columns):
        raise ValueError("上游缺少 cal_date 或 is_open 列")

    rows: list[CalendarRow] = []
    seen: set[date] = set()
    for record in frame.to_dict("records"):
        raw_day = str(record["cal_date"])
        try:
            if len(raw_day) != 8 or not raw_day.isascii() or not raw_day.isdigit():
                raise ValueError
            day = date(int(raw_day[:4]), int(raw_day[4:6]), int(raw_day[6:]))
        except ValueError:
            raise ValueError("cal_date 必须是有效的 YYYYMMDD 日期") from None
        if day.year != year:
            raise ValueError("上游返回了请求年份以外的日期")
        if day in seen:
            raise ValueError(f"上游日期重复：{day}")
        flag = str(record["is_open"])
        if flag not in {"0", "1", "0.0", "1.0"}:
            raise ValueError(f"{day} 的 is_open 必须是 0 或 1")
        seen.add(day)
        rows.append((market, day, int(float(flag)), None))
    return sorted(rows, key=lambda row: row[1])


def write_year(
    rows: list[CalendarRow], connection_factory: Callable[[], Any]
) -> tuple[int, int]:
    """单年事务内计数并批量 upsert，仅更新目标市场的开市标记。"""
    conn = connection_factory()
    try:
        cursor = conn.cursor()
        try:
            cursor.execute(
                "SELECT COUNT(*) AS existing_count FROM core_trade_calendar "
                "WHERE market=%s AND trade_date BETWEEN %s AND %s",
                (rows[0][0], rows[0][1], rows[-1][1]),
            )
            updated = int(cursor.fetchone()["existing_count"])
            cursor.executemany(UPSERT_SQL, rows)
            conn.commit()
            return len(rows) - updated, updated
        finally:
            cursor.close()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def import_calendars(
    market: str = "all",
    from_year: int = 2010,
    to_year: int = 2027,
    *,
    dry_run: bool = False,
    fetch: Callable[..., Any] | None = None,
    connection_factory: Callable[[], Any] | None = None,
) -> bool:
    """逐市场逐年处理；dry-run 汇总所有缺口，正式运行遇错即停。"""
    if market != "all" and market not in SOURCES:
        raise ValueError("market 仅支持 US、HK、BJ 或 all")
    if not 1 <= from_year <= to_year <= 9999:
        raise ValueError("年份必须满足 1 <= from-year <= to-year <= 9999")
    fetch = fetch or ts
    connection_factory = connection_factory or get_connection
    markets = tuple(SOURCES) if market == "all" else (market,)
    summaries = {name: Summary() for name in markets}
    success = True
    stop = False
    for name in markets:
        for year in range(from_year, to_year + 1):
            try:
                rows = fetch_year(name, year, fetch)
                expected = 366 if calendar.isleap(year) else 365
                if dry_run:
                    print(
                        f"{name} {year}：将写入 {len(rows)} 行，"
                        f"开市 {sum(row[2] for row in rows)} 天",
                        flush=True,
                    )
                    summaries[name].add(rows, 0, 0)
                if len(rows) != expected:
                    raise ValueError(
                        f"全自然日日历不完整：应有 {expected} 行，实际 {len(rows)} 行；"
                        "该年不写入，请待上游补齐后重跑"
                    )
                if not dry_run:
                    try:
                        inserted, updated = write_year(rows, connection_factory)
                    except Exception as exc:  # noqa: BLE001 -- 隐藏数据库异常中的连接信息
                        raise RuntimeError(
                            f"数据库写入失败（{type(exc).__name__}），"
                            "本年度未确认提交，请检查连接与权限后幂等重跑"
                        ) from None
                    summaries[name].add(rows, inserted, updated)
                    print(f"{name} {year}：已提交 {len(rows)} 行", flush=True)
            except (ValueError, RuntimeError) as exc:
                success = False
                print(f"错误：{name} {year}：{exc}", file=sys.stderr, flush=True)
                if not dry_run:
                    stop = True
                    break
        if stop:
            break

    for name, summary in summaries.items():
        period = f"{summary.first} ~ {summary.last}" if summary.total else "无数据"
        counts = (
            "dry-run 未写库，插入/更新未执行"
            if dry_run
            else f"插入 {summary.inserted} 行，更新 {summary.updated} 行"
        )
        print(
            f"{name} 合计：{counts}，总计 {summary.total} 行，"
            f"开市 {summary.open_days} 天，日期范围 {period}",
            flush=True,
        )
    return success


def main(argv: list[str] | None = None) -> int:
    """解析命令行并返回退出码；任何年度缺失或处理失败均返回 1。"""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--market", choices=(*SOURCES, "all"), default="all")
    parser.add_argument("--from-year", type=int, default=2010)
    parser.add_argument("--to-year", type=int, default=2027)
    parser.add_argument(
        "--dry-run", action="store_true", help="只查询和统计，不连接数据库"
    )
    args = parser.parse_args(argv)
    if not 1 <= args.from_year <= args.to_year <= 9999:
        parser.error("年份必须满足 1 <= from-year <= to-year <= 9999")
    return 0 if import_calendars(**vars(args)) else 1


if __name__ == "__main__":
    raise SystemExit(main())
