"""本地财务镜像新鲜度巡检。

每日 09:05 运行，检查本地表的最新日期并在过期时通过 redk dispatch
发送钉钉告警。核心财务表缺失或过期会告警；可选的 ETF/资金流/利率表
只有在数据库中已经建表时才纳入检查。

用法::

    python3 crawl/crawl_local_freshness.py
    python3 crawl/crawl_local_freshness.py --dry-run
    python3 crawl/crawl_local_freshness.py --db-path /tmp/fin-data.db --dry-run
"""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import date, datetime, timedelta, timezone
from typing import Any

try:  # 支持直跑脚本与 ``import crawl.crawl_local_freshness``。
    import _repo_root  # type: ignore
except ModuleNotFoundError:  # pragma: no cover - 仅包导入路径需要
    from crawl import _repo_root  # type: ignore  # noqa: F401

from core.db import get_connection
from strategies.redk.common import DISPATCH_PATH, dispatch_markdown

LOGGER = logging.getLogger("local_freshness")
BEIJING_TZ = timezone(timedelta(hours=8))

# Optional tables are deliberately listed here, rather than created by this
# checker.  This keeps freshness monitoring independent from migration order.
FRESHNESS_SPECS: tuple[dict[str, Any], ...] = (
    {
        "table": "fundamental_financial_statement",
        "date_column": "ann_date",
        "label": "财务三大表",
        "threshold_days": 10,
        "business_days": False,
        "optional": False,
    },
    {
        "table": "fina_dividend",
        "date_column": "ann_date",
        "label": "分红送股",
        "threshold_days": 3,
        "business_days": True,
        "optional": False,
    },
    {
        "table": "fina_repurchase",
        "date_column": "ann_date",
        "label": "股票回购",
        "threshold_days": 3,
        "business_days": True,
        "optional": False,
    },
    {
        "table": "fina_share_float",
        "date_column": "ann_date",
        "label": "限售股解禁",
        "threshold_days": 3,
        "business_days": True,
        "optional": False,
    },
    {
        "table": "etf_daily",
        "date_column": "trade_date",
        "label": "ETF 日线",
        "threshold_days": 3,
        "business_days": True,
        "optional": True,
    },
    {
        "table": "flow_hsgt_flow",
        "date_column": "trade_date",
        "label": "沪深港通资金",
        "threshold_days": 3,
        "business_days": True,
        # 南向成交跟港股开市日。用 A 股日历时，港股休市而 A 股开市会把阈值推过真实数据。
        "calendar": "HK",
        "optional": True,
    },
    {
        "table": "flow_block_trade",
        "date_column": "trade_date",
        "label": "大宗交易",
        "threshold_days": 3,
        "business_days": True,
        "optional": True,
    },
    {
        "table": "rate_shibor",
        "date_column": "date",
        "label": "Shibor",
        "threshold_days": 3,
        "business_days": True,
        "optional": True,
    },
)


def _today() -> date:
    return datetime.now(BEIJING_TZ).date()


def _as_date(value: Any) -> date | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    digits = "".join(ch for ch in str(value).strip() if ch.isdigit())
    if len(digits) < 8:
        return None
    try:
        return date(
            int(digits[:4]),
            int(digits[4:6]),
            int(digits[6:8]),
        )
    except ValueError:
        return None


def _business_day_cutoff(today: date, count: int) -> date:
    """Return the Nth most recent weekday, including ``today`` if applicable."""
    remaining = max(1, int(count))
    current = today
    while remaining > 1:
        current -= timedelta(days=1)
        if current.weekday() < 5:
            remaining -= 1
    return current


_HK_EXCHANGES = ("HKEX", "HK", "XHKG", "SEHK")


def _calendar_name(spec: dict[str, Any]) -> str:
    return "HK" if spec.get("calendar") == "HK" else "CN"


def _load_trade_days(
    connection: Any,
    today: date,
    count: int,
    *,
    market: str = "CN",
) -> list[date] | None:
    """最近 count 个开市日（新到旧）。日历不可用时返回 None，调用方退回工作日。

    ``market='HK'`` 只认港股日历。不带交易所过滤的 ``tushare_trade_cal`` 是 A 股，
    不能拿来当港股阈值。
    """
    needed = max(1, int(count))
    if market == "HK":
        placeholders = ", ".join(["%s"] * len(_HK_EXCHANGES))
        queries = (
            (
                "SELECT DISTINCT trade_date AS d FROM core_trade_calendar "
                "WHERE market = %s AND is_trade_day = 1 "
                "AND trade_date <= %s ORDER BY d DESC LIMIT %s",
                ("HK", today.isoformat(), needed),
            ),
            (
                "SELECT DISTINCT cal_date AS d FROM tushare_trade_cal "
                "WHERE is_open = 1 AND UPPER(COALESCE(exchange,'')) "
                f"IN ({placeholders}) AND cal_date <= %s "
                "ORDER BY d DESC LIMIT %s",
                (*_HK_EXCHANGES, today.strftime("%Y%m%d"), needed),
            ),
        )
    else:
        queries = (
            (
                "SELECT DISTINCT trade_date AS d FROM core_trade_calendar "
                "WHERE market IN ('SH', 'SZ') AND is_trade_day = 1 "
                "AND trade_date <= %s ORDER BY d DESC LIMIT %s",
                (today.isoformat(), needed),
            ),
            (
                "SELECT DISTINCT cal_date AS d FROM tushare_trade_cal "
                "WHERE is_open = 1 AND cal_date <= %s "
                "ORDER BY d DESC LIMIT %s",
                (today.strftime("%Y%m%d"), needed),
            ),
        )
    for sql, params in queries:
        try:
            rows = connection.execute(sql, params).fetchall()
        except Exception as exc:  # noqa: BLE001 - 日历表可能尚未建
            LOGGER.info("交易日历查询跳过: %s", exc)
            try:
                connection.rollback()
            except Exception:
                pass
            continue
        days: list[date] = []
        seen: set[date] = set()
        for row in rows or []:
            raw = _row_value(row, "d")
            parsed = _as_date(raw)
            if parsed and parsed not in seen:
                seen.add(parsed)
                days.append(parsed)
        if len(days) >= needed:
            return days[:needed]
    return None


def _cutoff(
    today: date,
    spec: dict[str, Any],
    trade_days: list[date] | None = None,
) -> tuple[date, str]:
    days = int(spec["threshold_days"])
    if spec.get("business_days"):
        if trade_days and len(trade_days) >= days:
            return trade_days[days - 1], "trade_calendar"
        return _business_day_cutoff(today, days), "weekday"
    return today - timedelta(days=days), "calendar_days"


def _row_value(row: Any, key: str) -> Any:
    if isinstance(row, dict):
        return row.get(key)
    try:
        return row[key]
    except (IndexError, KeyError, TypeError):
        return row[0]


def inspect_freshness(
    *, db_path: str | None = None, today: date | None = None
) -> dict[str, Any]:
    """Inspect configured tables without creating or mutating any table.

    The returned structure is intentionally JSON-friendly so callers and tests
    can consume the same result that the CLI reports.
    """
    check_date = today or _today()
    checked: list[dict[str, Any]] = []
    issues: list[str] = []

    try:
        connection = get_connection(db_path)
    except Exception as exc:  # noqa: BLE001  # pragma: no cover - deployment DB
        message = f"本地财务新鲜度巡检无法连接数据库：{exc}"
        return {"ok": False, "checked": [], "skipped": [], "issues": [message]}

    try:
        needs: dict[str, int] = {}
        for spec in FRESHNESS_SPECS:
            if not spec.get("business_days"):
                continue
            calendar = _calendar_name(spec)
            needs[calendar] = max(needs.get(calendar, 1), int(spec["threshold_days"]))
        trade_days_by_calendar = {
            calendar: _load_trade_days(
                connection, check_date, count, market=calendar
            )
            for calendar, count in needs.items()
        }
        for spec in FRESHNESS_SPECS:
            table = str(spec["table"])
            date_column = str(spec["date_column"])
            calendar = _calendar_name(spec)
            trade_days = (
                trade_days_by_calendar.get(calendar) if spec.get("business_days") else None
            )
            cutoff, basis = _cutoff(check_date, spec, trade_days)
            try:
                row = connection.execute(
                    f"SELECT MAX(`{date_column}`) AS max_date FROM `{table}`"
                ).fetchone()
            except Exception as exc:  # noqa: BLE001  # database backends vary
                try:
                    connection.rollback()
                except Exception:
                    pass
                if spec.get("optional"):
                    checked.append(
                        {
                            "table": table,
                            "label": spec["label"],
                            "status": "skipped",
                            "reason": "table_missing",
                        }
                    )
                    LOGGER.info("跳过未建的可选表 %s: %s", table, exc)
                    continue
                message = f"{spec['label']}表 {table} 无法查询：{exc}"
                checked.append(
                    {
                        "table": table,
                        "label": spec["label"],
                        "status": "error",
                        "reason": str(exc),
                    }
                )
                issues.append(message)
                continue

            latest = _as_date(_row_value(row, "max_date")) if row else None
            ok = latest is not None and latest >= cutoff
            item = {
                "table": table,
                "label": spec["label"],
                "date_column": date_column,
                "latest": latest.isoformat() if latest else None,
                "cutoff": cutoff.isoformat(),
                "cutoff_basis": basis,
                "calendar": calendar if spec.get("business_days") else None,
                "status": "ok" if ok else "stale",
            }
            checked.append(item)
            if not ok:
                latest_text = latest.isoformat() if latest else "N/A"
                issues.append(
                    f"{spec['label']}（{table}.{date_column}）最新 {latest_text}，"
                    f"阈值 {cutoff.isoformat()}"
                )
    finally:
        connection.close()

    return {
        "ok": not issues,
        "checked": checked,
        "skipped": [item for item in checked if item["status"] == "skipped"],
        "issues": issues,
    }


def _report(result: dict[str, Any]) -> str:
    checked = result.get("checked") or []
    lines = ["本地财务数据新鲜度巡检"]
    for item in checked:
        if item.get("status") == "skipped":
            lines.append(f"- {item['label']}：跳过（可选表未建）")
            continue
        latest = item.get("latest", "N/A")
        lines.append(
            f"- {item['label']}：{item.get('status')}，最新 {latest}，"
            f"阈值 {item.get('cutoff', 'N/A')}"
        )
    issues = result.get("issues") or []
    if issues:
        lines.append("异常：" + "；".join(issues))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="本地财务数据新鲜度巡检")
    parser.add_argument("--dry-run", action="store_true", help="只检查，不推送钉钉")
    parser.add_argument("--db-path", default=None, help="可选 SQLite 路径（测试/本地）")
    args = parser.parse_args(argv)

    result = inspect_freshness(db_path=args.db_path)
    report = _report(result)
    if result["ok"]:
        if args.dry_run:
            print(report)
        return 0

    LOGGER.warning(report)
    if args.dry_run:
        print(report)
        return 1

    event_key = f"local_freshness_{_today().isoformat()}"
    if not DISPATCH_PATH.is_file():
        LOGGER.error("dispatch 不存在: %s", DISPATCH_PATH)
        print(report)
        return 1
    result = dispatch_markdown(
        "本地财务数据新鲜度告警",
        report,
        event_key=event_key,
        report_name=f"{event_key}.md",
    )
    if not isinstance(result, dict) or not result.get("ok"):
        LOGGER.error("钉钉推送失败: %s", result)
    print(report)
    return 1


if __name__ == "__main__":
    sys.exit(main())
