"""Tushare anns_d 按日拉取全市场公告，幂等沉淀到 text_announcement。"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import re
import sys
import time
from datetime import date, timedelta
from typing import Any
from urllib.parse import urlsplit

if __package__ in (None, ""):
    import _repo_root  # noqa: F401

from clients.tushare_client_pool import _read_env_token
from core.db import get_connection
from crawl._aspd_persist import (
    beijing_today,
    build_instrument_index,
    load_a_share_instruments,
    lookup_instrument_id,
)

logger = logging.getLogger("crawl.tushare_announcements")

UPSERT_SQL = (
    "INSERT INTO `text_announcement` "
    "(`ann_id`,`title`,`publish_date`,`instrument_id`,`type`,`url`,`content_summary`) "
    "VALUES (%s,%s,%s,%s,%s,%s,%s) "
    "ON DUPLICATE KEY UPDATE "
    "`title`=VALUES(`title`), `publish_date`=VALUES(`publish_date`), "
    "`instrument_id`=COALESCE(VALUES(`instrument_id`),`instrument_id`), "
    "`type`=COALESCE(VALUES(`type`),`type`), `url`=VALUES(`url`), "
    "`content_summary`=COALESCE(VALUES(`content_summary`),`content_summary`)"
)
ROW_FIELDS = (
    "ann_id",
    "title",
    "publish_date",
    "instrument_id",
    "type",
    "url",
    "content_summary",
)


def date_window(
    days: int = 3,
    start_date: str | None = None,
    end_date: str | None = None,
    limit_days_max: int = 60,
    force: bool = False,
) -> tuple[date, date]:
    """包含首尾日；单传结束日时往前取 days 天，单传开始日时结束于今天。"""
    if days < 1 or limit_days_max < 1:
        raise ValueError("days 和 limit-days-max 必须大于 0")

    def parse(raw: str) -> date:
        if not re.fullmatch(r"[0-9]{8}", raw):
            raise ValueError("日期必须为 YYYYMMDD")
        return date.fromisoformat(raw)

    end = parse(end_date) if end_date else date.fromisoformat(beijing_today())
    start = parse(start_date) if start_date else end - timedelta(days=days - 1)
    count = (end - start).days + 1
    if count < 1:
        raise ValueError("start-date 不能晚于 end-date")
    # 自定义保护只能收紧；超过 60 天始终必须显式 --force。
    if count > min(limit_days_max, 60) and not force:
        raise ValueError(f"日期跨度 {count} 天超过保护上限，需显式 --force")
    return start, end


def map_announcement_record(rec: dict[str, Any], index: dict[str, Any]) -> tuple | None:
    """解析 PDF 文件名作幂等键；证券关联失败允许 NULL，坏日期/空标题跳过。"""
    title = str(rec.get("title") or "").strip()
    ts_code = str(rec.get("ts_code") or "").strip()
    ann_date = str(rec.get("ann_date") or "").strip()
    if not title or not re.fullmatch(r"[0-9]{8}", ann_date):
        return None
    try:
        publish_date = date.fromisoformat(ann_date).isoformat()
    except ValueError:
        return None
    url = str(rec.get("url") or "").strip()
    try:
        filename = urlsplit(url).path.rsplit("/", 1)[-1]
    except ValueError:
        filename = ""
    match = re.fullmatch(r"([A-Za-z0-9_-]{1,64})\.pdf", filename, flags=re.IGNORECASE)
    ann_id = (
        match.group(1)
        if match
        else hashlib.sha256(
            json.dumps([ts_code, ann_date, title[:40]], ensure_ascii=False).encode(
                "utf-8"
            )
        ).hexdigest()
    )
    code, _, market = ts_code.partition(".")
    instrument_id = lookup_instrument_id(index, code, market or None)
    return ann_id, title[:256], publish_date, instrument_id, None, url[:256], None


def run_announcements(
    start: date, end: date, *, dry_run: bool = False
) -> dict[str, Any]:
    """每天仅一次 anns_d 请求；逐日提交，单日失败继续并记录非零退出状态。"""
    import tushare as ts

    stats: dict[str, Any] = {
        "fetched": 0,
        "upserted": 0,
        "mapped": 0,
        "skipped": 0,
        "errors": 0,
        "dry_run": dry_run,
    }
    try:
        token = _read_env_token()
        if not token:
            raise ValueError("未配置 TUSHARE_TOKEN")
        pro = ts.pro_api(token)
        index = build_instrument_index([])
        conn = get_connection()
        try:
            index = build_instrument_index(
                load_a_share_instruments(conn, listed_only=False)
            )
        except Exception:
            logger.exception("证券关联加载失败，instrument_id 将置 NULL")
        finally:
            conn.close()
        sample_count = 0
        for offset in range((end - start).days + 1):
            if offset:
                time.sleep(0.5)
            day = (start + timedelta(days=offset)).strftime("%Y%m%d")
            try:
                frame = pro.anns_d(start_date=day, end_date=day)
                records = (
                    []
                    if frame is None
                    else frame.where(frame.notna(), None).to_dict("records")
                )
                stats["fetched"] += len(records)
                rows: dict[str, tuple] = {}
                for rec in records:
                    row = map_announcement_record(rec, index)
                    if row is None or row[0] in rows:
                        stats["skipped"] += 1
                        continue
                    rows[row[0]] = row
                    stats["mapped"] += int(row[3] is not None)
                    if dry_run and sample_count < 5:
                        print(
                            json.dumps(dict(zip(ROW_FIELDS, row)), ensure_ascii=False),
                            flush=True,
                        )
                        sample_count += 1
                if rows and not dry_run:
                    conn = get_connection()
                    try:
                        conn.executemany(UPSERT_SQL, list(rows.values()))
                        conn.commit()
                        stats["upserted"] += len(rows)
                    finally:
                        conn.close()
                logger.info(
                    "day=%s fetched=%s valid=%s dry_run=%s",
                    day,
                    len(records),
                    len(rows),
                    dry_run,
                )
            except Exception:
                stats["errors"] += 1
                logger.exception("公告处理失败 day=%s", day)
    except Exception:
        stats["errors"] += 1
        logger.exception("公告任务初始化失败")
    return stats


def main(argv: list[str] | None = None) -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    ap = argparse.ArgumentParser(
        description="Tushare 全市场公告按日入库 text_announcement"
    )
    ap.add_argument("--days", type=int, default=3, help="最近 N 天，含今天（默认 3）")
    ap.add_argument("--start-date", help="开始日 YYYYMMDD，覆盖 days")
    ap.add_argument("--end-date", help="结束日 YYYYMMDD，默认今天")
    ap.add_argument(
        "--dry-run", action="store_true", help="只解析，打印前 5 条，不写库"
    )
    ap.add_argument(
        "--limit-days-max", type=int, default=60, help="未 force 时最多天数，最高 60"
    )
    ap.add_argument("--force", action="store_true", help="允许超过日期跨度保护")
    args = ap.parse_args(argv)
    try:
        start, end = date_window(
            args.days, args.start_date, args.end_date, args.limit_days_max, args.force
        )
    except ValueError as exc:
        ap.error(str(exc))
    stats = run_announcements(start, end, dry_run=args.dry_run)
    print(json.dumps(stats, ensure_ascii=False), flush=True)
    return 1 if stats["errors"] else 0


if __name__ == "__main__":
    sys.exit(main())
