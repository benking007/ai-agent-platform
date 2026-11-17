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


_ANALYSIS_CANDIDATE_CAP = 200
_GREETING_ONLY = re.compile(
    r"^(?:你好|您好|嗨|hi|hello|hey|在吗|早上好|晚上好|早安|晚安|"
    r"你是谁|你能做什么|你会做什么|你会什么|你有什么技能|你有什么功能|"
    r"你能帮我做什么|介绍一下你自己|介绍下你自己)"
    r"(?:呀|啊|呢|吧|哦|哈|！|!|？|\?|。|\.|~|～|,|，|\s)*$",
    re.IGNORECASE,
)
_EXAMPLE_SPAN = re.compile(
    r"(?:例如|比如|比方说|譬如|举例(?:来说)?|for example|e\.g\.|such as)"
    r"\s*[:：]?\s*[^。！？!?\n]{0,220}",
    re.IGNORECASE,
)
_SAMPLE_BLOCK = re.compile(
    r"(?:你可以这样问|可以这样问我|你可以问我|可以这么问|试试这些问题|示例问题|举个例子)"
    r"\s*[:：]?.*?(?:\n\s*\n|$)",
    re.IGNORECASE | re.DOTALL,
)


def strip_search_boilerplate(text: str) -> str:
    """Drop canned examples so a ticker in a sample prompt is not a real hit."""
    cleaned = _SAMPLE_BLOCK.sub(" ", str(text or ""))
    return _EXAMPLE_SPAN.sub(" ", cleaned)


def analysis_match_tier(user_message: str, answer: str, query: str) -> int | None:
    """0 when the person asked about the query, 1 when the reply discusses it.

    Greeting threads and matches that only survive inside an example are not
    conversations about that name.
    """
    words = [word for word in str(query or "").lower().split() if word][:6]
    if not words:
        return 0
    question = str(user_message or "")
    folded = question.lower()
    asked = all(word in folded for word in words)
    if _GREETING_ONLY.match(question.strip()) and not asked:
        return None
    if asked:
        return 0
    body = strip_search_boilerplate(answer).lower()
    if all(word in body for word in words):
        return 1
    return None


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
        if category in {'bot','analysis','library'}:
            from .mybot_internal import public_bot_predicate
            sql+=' AND '+public_bot_predicate(conn,'b')
        if category=='analysis':sql+=" AND COALESCE(r.origin,'')<>'microapp_build'"
        alias = {"bot": "b", "analysis": "r", "library": "l", "product": "w"}[category]
        rank_query = category == "analysis" and bool(query.strip())
        if rank_query:
            rank_sql, rank_params = _where_match(("r.user_message",), query)
            rank_cond = rank_sql.removeprefix(" AND ")
            order_sql = f" ORDER BY CASE WHEN {rank_cond} THEN 0 ELSE 1 END, r.id DESC "
            rows = conn.execute(
                sql + match + order_sql + " LIMIT ? OFFSET ?",
                (uid, *params, *rank_params, _ANALYSIS_CANDIDATE_CAP, 0),
            ).fetchall()
            ranked = []
            for row in rows:
                tier = analysis_match_tier(row["title"], row["summary"], query)
                if tier is None:
                    continue
                ranked.append((tier, -int(row["id"]), row))
            ranked.sort()
            page = [row for _, _, row in ranked[offset:offset + limit]]
            has_more = offset + limit < len(ranked)
        else:
            rows = conn.execute(sql + match + f" ORDER BY {alias}.id DESC LIMIT ? OFFSET ?", (uid, *params, limit + 1, offset)).fetchall()
            page = list(rows[:limit])
            has_more = len(rows) > limit
        items = []
        for row in page:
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
            "WHERE r.id=? AND r.user_id=? AND r.status IN ('succeeded','partial','failed','cancelled','expired') AND COALESCE(r.origin,'')<>'microapp_build'",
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
