"""Read-only, owner-scoped search across MyBot's persisted collections.

Synchronous endpoints deliberately run in FastAPI's worker pool. Search never
materializes every run/file, calls a model, refreshes quotes or indexes uploads
on the API event loop. Each collection has its own bounded page.
"""
from __future__ import annotations

import re

from fastapi import APIRouter, Depends, HTTPException, Query

from .auth import get_current_user
from .db import get_conn
from .library_page import split_library_page_marker, visible_assistant_body
from .mybot_public_delivery import public_run_text
from .mybot_public_response import NEUTRAL_UNAVAILABLE_RESPONSE, sanitize_public_response
from .product_catalog import search_products

router = APIRouter(prefix="/api/mybot-search", tags=["mybot-search"])
KINDS = ("bot", "analysis", "library", "product")
_SUMMARY_SCAN_CAP = 12000


def _positive_id(value) -> int | None:
    text = str(value or "").strip()
    if not re.fullmatch(r"[1-9][0-9]{0,18}", text):
        return None
    parsed = int(text)
    return parsed if parsed <= 9223372036854775807 else None


def _complete_excerpt(value: str | None, cap: int = _SUMMARY_SCAN_CAP) -> str:
    """Never publish a SQL-truncated diagnostic as an apparently clean fragment.

    Fetch one sentinel character beyond the bounded scan. If truncated, keep
    only complete sentences/paragraphs, or no preview for a single giant unit.
    The actual report remains available through its owned result endpoint.
    """
    text = str(value or "")
    if len(text) <= cap:
        return text
    prefix = text[:cap]
    ends = [match.end() for match in re.finditer(r"[。！？!?](?:[\s]|$)|\n\s*\n", prefix)]
    return prefix[:ends[-1]] if ends else ""


def _where_match(fields: tuple[str, ...], text: str) -> tuple[str, list[str]]:
    """AND words, OR fields; SQL wildcards in user text remain literal."""
    words = text.lower().split()[:6]
    clauses, params = [], []
    for word in words:
        escaped = word.replace("!", "!!").replace("%", "!%").replace("_", "!_")
        clauses.append("(" + " OR ".join(f"LOWER(COALESCE({field}, '')) LIKE ? ESCAPE '!'" for field in fields) + ")")
        params.extend([f"%{escaped}%"] * len(fields))
    return (" AND " + " AND ".join(clauses) if clauses else ""), params


def _plain(value: str | None, limit: int = 180, *, generated: bool = False) -> str:
    text = str(value or "")
    if generated:
        text = sanitize_public_response(text).text
        if text == NEUTRAL_UNAVAILABLE_RESPONSE:
            return ""
    text = re.sub(r"<!--.*?-->", "", text, flags=re.S)
    text = re.sub(r"[\s#*`_>]+", " ", text).strip()
    return text[:limit]


def search_collections(conn, uid: int, *, query: str, kind: str, offset: int, limit: int) -> dict:
    groups = {}
    for category in KINDS if kind == "all" else (kind,):
        if category == "product":
            groups[category] = search_products(conn, uid, query=query, offset=offset, limit=limit)
            continue
        fields = {
            "bot": ("b.name", "b.persona"),
            "analysis": ("r.user_message", "r.answer", "b.name"),
            "library": ("l.title", "l.summary", "b.name"),
            "product": ("w.symbol", "w.name"),
        }[category]
        match, params = _where_match(fields, query)
        if category == "bot":
            sql = "SELECT b.id,b.name,b.icon,SUBSTR(b.persona,1,500) AS summary,b.created_at FROM mybot b WHERE b.user_id=?"
        elif category == "analysis":
            sql = ("SELECT r.id,r.bot_id,b.name AS bot_name,r.status,SUBSTR(r.user_message,1,500) AS title,"
                   "SUBSTR(r.answer,1,12001) AS summary,r.created_at FROM mybot_run r "
                   "JOIN mybot b ON b.id=r.bot_id AND b.user_id=r.user_id "
                   "WHERE r.user_id=? AND r.status IN ('succeeded','partial','failed','cancelled','expired') "
                   "AND COALESCE(r.answer,'') != ''")
        elif category == "library":
            sql = ("SELECT l.id,l.bot_id,b.name AS bot_name,l.kind,l.title,SUBSTR(l.summary,1,1001) AS summary,"
                   "l.source,l.mime,l.created_at FROM library_item l "
                   "JOIN mybot b ON b.id=l.bot_id AND b.user_id=l.user_id "
                   "WHERE l.user_id=? AND l.source != 'artifact'")
        else:
            sql = "SELECT w.id,w.symbol,w.name,w.type,w.market,w.exchange,w.group_id,w.created_at FROM watchlist_item w WHERE w.user_id=?"
        alias = {"bot": "b", "analysis": "r", "library": "l", "product": "w"}[category]
        rows = conn.execute(sql + match + f" ORDER BY {alias}.id DESC LIMIT ? OFFSET ?", (uid, *params, limit + 1, offset)).fetchall()
        items = []
        for row in rows[:limit]:
            item = dict(row)
            item["category"] = category
            if category == "bot":
                item["title"] = item.pop("name")
                item["bot_id"] = int(item["id"])
                # Persona is user-authored; do not reinterpret it as a report.
                item["summary"] = _plain(item["summary"])
            elif category == "analysis":
                text = public_run_text(_complete_excerpt(item["summary"]), status=item["status"]).text
                item["summary"] = _plain(split_library_page_marker(visible_assistant_body(text))[0], generated=True)
                item["title"] = _plain(item["title"], 160) or "分析记录"
            elif category == "library":
                generated = item["source"] == "bot"
                item["title"] = _plain(item["title"], 160, generated=generated) or "资料"
                item["summary"] = _plain(_complete_excerpt(item["summary"], 1000) if generated else item["summary"], generated=generated)
            else:
                item["title"] = item["name"] or item["symbol"]
                item["summary"] = item["symbol"]
            items.append(item)
        has_more = len(rows) > limit
        groups[category] = {"items": items, "has_more": has_more, "next_offset": offset + limit if has_more else None}
    return {"query": query, "kind": kind, "offset": offset, "groups": groups}


@router.get("")
def search(
    q: str = Query(default="", max_length=120),
    kind: str = Query(default="all", pattern="^(all|bot|analysis|library|product)$"),
    offset: int = Query(default=0, ge=0, le=10000),
    limit: int = Query(default=12, ge=1, le=20),
    user: dict = Depends(get_current_user),
):
    with get_conn() as conn:
        return search_collections(conn, int(user["id"]), query=q.strip(), kind=kind, offset=offset, limit=limit)


@router.get("/analysis/{run_id}")
def analysis(run_id: int, user: dict = Depends(get_current_user)):
    uid = int(user["id"])
    with get_conn() as conn:
        row = conn.execute(
            "SELECT r.id,r.bot_id,r.status,SUBSTR(r.user_message,1,500) AS title,"
            "SUBSTR(r.answer,1,200001) AS answer FROM mybot_run r "
            "JOIN mybot b ON b.id=r.bot_id AND b.user_id=r.user_id "
            "WHERE r.id=? AND r.user_id=? AND r.status IN ('succeeded','partial','failed','cancelled','expired')",
            (run_id, uid),
        ).fetchone()
        if row is None:
            raise HTTPException(status_code=404, detail="记录不存在")
        answer = public_run_text(_complete_excerpt(row["answer"], 200000), status=row["status"]).text
        body, marker = split_library_page_marker(visible_assistant_body(answer))
        title = _plain(row["title"], 160) or "分析记录"
        reader = {"title": title, "markdown": body, "toc": []}
        page_id = _positive_id(marker.get("id")) if marker else None
        if page_id:
            page = conn.execute("SELECT id FROM library_item WHERE id=? AND user_id=? AND bot_id=?", (page_id, uid, row["bot_id"])).fetchone()
            if page:
                reader = {"title": _plain(marker.get("title"), 160, generated=True) or title, "libraryItemId": int(page["id"]), "toc": marker.get("toc") or []}
        return {"id": int(row["id"]), "bot_id": int(row["bot_id"]), "reader": reader}
