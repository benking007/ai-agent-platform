"""巨潮公告的本地降级读取，使用既有 text_announcement / core_instruments。"""

from __future__ import annotations

import re
from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import urljoin

from core.db import get_connection


def query_local_announcements(
    code: str,
    *,
    days: int = 90,
    page_size: int = 30,
    page_num: int = 1,
    se_date: str = "",
    search_key: str = "",
) -> list[dict[str, Any]]:
    """默认最近 90 个自然日；合法 se_date 覆盖窗口，非法区间忽略。"""
    if not re.fullmatch(r"[0-9]{6}", code):
        raise ValueError("code 必须为 6 位数字")
    if days < 1 or not 1 <= page_size <= 100 or not 1 <= page_num <= 50:
        raise ValueError("days/page_size/page_num 超出允许范围")
    end = datetime.now(timezone(timedelta(hours=8))).date()
    start = end - timedelta(days=days - 1)
    if se_date:
        try:
            left, right = se_date.split("~")
            parsed_start = date.fromisoformat(left)
            parsed_end = date.fromisoformat(right)
            if parsed_start <= parsed_end:
                start, end = parsed_start, parsed_end
        except ValueError:
            pass
    sql = (
        "SELECT a.title, a.type, a.publish_date, a.ann_id, a.url "
        "FROM `text_announcement` a "
        "JOIN `core_instruments` i ON i.id = a.instrument_id "
        "WHERE i.code = %s AND i.market IN ('SH','SZ','BJ') "
        "AND (i.is_index = 0 OR i.is_index IS NULL) "
        "AND a.publish_date BETWEEN %s AND %s "
    )
    params: list[Any] = [code, start.isoformat(), end.isoformat()]
    if search_key:
        sql += "AND LOCATE(%s, a.title) > 0 "
        params.append(search_key)
    sql += "ORDER BY a.publish_date DESC, a.id DESC LIMIT %s OFFSET %s"
    params.extend([page_size, (page_num - 1) * page_size])
    conn = get_connection()
    try:
        rows = conn.execute(sql, tuple(params)).fetchall()
        return [
            {
                "title": row["title"] or "",
                "type": row["type"] or "",
                "date": str(row["publish_date"])[:10],
                "anno_id": row["ann_id"],
                # 旧爬虫可能存相对 PDF 路径，也统一成绝对地址。
                "url": urljoin("https://static.cninfo.com.cn/", row["url"])
                if row["url"]
                else "",
                "adjunct_url": "",
            }
            for row in rows
        ]
    finally:
        conn.close()
