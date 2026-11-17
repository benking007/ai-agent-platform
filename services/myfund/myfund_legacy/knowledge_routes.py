"""Authenticated, user-isolated knowledge graph API."""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query

from app.auth import get_current_user
from app.db import get_conn
from app.knowledge import (
    get_reindex_status,
    retry_failed_documents,
    start_reindex_user_documents,
)

router = APIRouter(prefix="/api/knowledge", tags=["knowledge"])

_ENTITY_TYPES = {"stock", "hk", "us", "fund", "industry", "concept", "date", "keyword"}
_DOC_STATUSES = {"pending", "done", "failed"}
CurrentUser = Annotated[dict, Depends(get_current_user)]


def read_path_for(user_id: int, rel_path: str) -> str:
    prefix = f"{user_id}/artifacts/"
    return rel_path.removeprefix(prefix)


def _json_dict(value: Any) -> dict:
    try:
        parsed = json.loads(value or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _row_dict(row) -> dict:
    keys = row.keys()
    return {key: row[key] for key in keys}


def _entity_dict(row) -> dict:
    item = _row_dict(row)
    meta = _json_dict(item.get("meta"))
    item["meta"] = meta
    item["watchlisted"] = bool(
        meta.get("watchlisted") or meta.get("matched_watchlist_ids")
    )
    return item


def _node_size(doc_count: int, mention_total: int) -> int:
    weighted = max(1, int(doc_count)) + max(0, int(mention_total)) * 0.35
    return max(12, min(64, round(12 + 7 * math.log2(weighted + 1))))


@router.get("/graph")
def knowledge_graph(
    user: CurrentUser,
    limit: int = Query(300, ge=1, le=1000),
    entity_type: str | None = Query(default=None),
    watchlisted: bool = Query(default=False),
    include_docs: bool = Query(default=False),
):
    if entity_type is not None and entity_type not in _ENTITY_TYPES:
        raise HTTPException(status_code=400, detail="不支持的实体类型")
    user_id = int(user["id"])
    sql = "SELECT * FROM knowledge_entity WHERE user_id = ? AND doc_count >= 1"
    params: list[Any] = [user_id]
    if entity_type:
        sql += " AND entity_type = ?"
        params.append(entity_type)
    else:
        # date/keyword 是噪声维度（每份报告多日期），默认图谱不展示；
        # 需要时前端显式传 entity_type=date 查看时间线。
        sql += " AND entity_type NOT IN ('date', 'keyword')"
    sql += " ORDER BY doc_count DESC, mention_total DESC, id"
    with get_conn() as conn:
        rows = conn.execute(sql, params).fetchall()
        entities = [_entity_dict(row) for row in rows]
        if watchlisted:
            entities = [item for item in entities if item["watchlisted"]]
        entities = entities[:limit]
        selected_ids = {int(item["id"]) for item in entities}
        edge_rows = conn.execute(
            "SELECT source_id, target_id, rel_type, weight, relation_note, "
            "relation_type, relation_checked FROM knowledge_edge "
            "WHERE user_id = ? AND source_kind = 'entity' AND target_kind = 'entity' "
            "AND rel_type IN ('co_occur', 'watchlist') "
            "ORDER BY weight DESC, id",
            (user_id,),
        ).fetchall()
        document_rows = []
        direct_rows = []
        if include_docs:
            document_rows = conn.execute(
                "SELECT * FROM knowledge_doc WHERE user_id = ? AND status = 'done' "
                "ORDER BY COALESCE(updated_at, created_at) DESC, id DESC LIMIT 50",
                (user_id,),
            ).fetchall()
            direct_rows = conn.execute(
                "SELECT source_id, target_id, rel_type, weight, relation_note, "
                "relation_type, relation_checked FROM knowledge_edge "
                "WHERE user_id = ? AND source_kind = 'doc' AND target_kind = 'entity' "
                "AND rel_type IN ('mentions', 'task_symbol') ORDER BY weight DESC, id",
                (user_id,),
            ).fetchall()
            if watchlisted:
                connected_doc_ids = {
                    int(row["source_id"])
                    for row in direct_rows
                    if int(row["target_id"]) in selected_ids
                }
                document_rows = [
                    row for row in document_rows if int(row["id"]) in connected_doc_ids
                ]

    nodes = [
        {
            "id": int(item["id"]),
            "entity_type": item["entity_type"],
            "name": item["name"],
            "code": item["code"],
            "watchlisted": item["watchlisted"],
            "doc_count": int(item["doc_count"] or 0),
            "mention_total": int(item["mention_total"] or 0),
            "size": _node_size(item["doc_count"], item["mention_total"]),
        }
        for item in entities
    ]
    links = [
        {
            "source_id": int(row["source_id"]),
            "target_id": int(row["target_id"]),
            "rel_type": row["rel_type"],
            "weight": int(row["weight"] or 0),
            "relation_note": row["relation_note"],
            "relation_type": row["relation_type"],
            "relation_checked": int(row["relation_checked"] or 0),
        }
        for row in edge_rows
        if int(row["source_id"]) in selected_ids
        and int(row["target_id"]) in selected_ids
    ]
    if include_docs:
        document_ids = {int(row["id"]) for row in document_rows}
        nodes.extend(
            {
                # Entity ids are positive.  Negative graph ids prevent a document
                # row with the same database id from colliding in ECharts.
                "id": -int(row["id"]),
                "doc_id": int(row["id"]),
                "node_kind": "doc",
                "entity_type": "doc",
                "is_document": True,
                "name": row["title"] or Path(row["rel_path"]).name,
                "title": row["title"],
                "rel_path": row["rel_path"],
                "read_path": read_path_for(user_id, row["rel_path"]),
                "doc_date": row["doc_date"],
                "doc_count": 1,
                "mention_total": 0,
                "watchlisted": False,
                "size": 18,
            }
            for row in document_rows
        )
        links.extend(
            {
                "source_id": -int(row["source_id"]),
                "target_id": int(row["target_id"]),
                "rel_type": row["rel_type"],
                "weight": int(row["weight"] or 0),
                "relation_note": row["relation_note"],
                "relation_type": row["relation_type"],
                "relation_checked": int(row["relation_checked"] or 0),
            }
            for row in direct_rows
            if int(row["source_id"]) in document_ids
            and int(row["target_id"]) in selected_ids
        )
    return {"nodes": nodes, "links": links}


@router.get("/stats")
def knowledge_stats(user: CurrentUser):
    user_id = int(user["id"])
    with get_conn() as conn:
        doc = conn.execute(
            "SELECT COUNT(*) AS n, MAX(updated_at) AS latest FROM knowledge_doc "
            "WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        entity = conn.execute(
            "SELECT COUNT(*) AS n FROM knowledge_entity "
            "WHERE user_id = ? AND doc_count >= 1",
            (user_id,),
        ).fetchone()
        edge = conn.execute(
            "SELECT COUNT(*) AS n FROM knowledge_edge WHERE user_id = ?",
            (user_id,),
        ).fetchone()
        statuses = conn.execute(
            "SELECT status, COUNT(*) AS n FROM knowledge_doc WHERE user_id = ? "
            "GROUP BY status",
            (user_id,),
        ).fetchall()
    return {
        "doc_count": int(doc["n"] if doc else 0),
        "entity_count": int(entity["n"] if entity else 0),
        "edge_count": int(edge["n"] if edge else 0),
        "last_extracted_at": doc["latest"] if doc else None,
        "documents_by_status": {row["status"]: int(row["n"]) for row in statuses},
    }


@router.get("/entities/{entity_id}")
def knowledge_entity_detail(entity_id: int, user: CurrentUser):
    user_id = int(user["id"])
    with get_conn() as conn:
        entity = conn.execute(
            "SELECT * FROM knowledge_entity WHERE id = ? AND user_id = ? "
            "AND doc_count >= 1",
            (entity_id, user_id),
        ).fetchone()
        if entity is None:
            raise HTTPException(status_code=404, detail="实体不存在")

        direct_edges = conn.execute(
            "SELECT source_id, target_id, rel_type, weight, relation_note, "
            "relation_type, relation_checked FROM knowledge_edge "
            "WHERE user_id = ? AND source_kind = 'doc' AND target_kind = 'entity' "
            "AND target_id = ? AND rel_type IN ('mentions', 'task_symbol')",
            (user_id, entity_id),
        ).fetchall()
        doc_edges: dict[int, list[dict[str, Any]]] = {}
        for edge in direct_edges:
            doc_edges.setdefault(int(edge["source_id"]), []).append(
                {
                    "source_id": int(edge["source_id"]),
                    "target_id": int(edge["target_id"]),
                    "rel_type": edge["rel_type"],
                    "weight": int(edge["weight"] or 0),
                    "relation_note": edge["relation_note"],
                    "relation_type": edge["relation_type"],
                    "relation_checked": int(edge["relation_checked"] or 0),
                }
            )
        documents: list[dict] = []
        for doc_id, edges in doc_edges.items():
            row = conn.execute(
                "SELECT * FROM knowledge_doc WHERE id = ? AND user_id = ?",
                (doc_id, user_id),
            ).fetchone()
            if row is not None:
                item = _row_dict(row)
                item["read_path"] = read_path_for(user_id, item["rel_path"])
                item["relations"] = {edge["rel_type"]: edge["weight"] for edge in edges}
                item["edges"] = edges
                documents.append(item)
        documents.sort(
            key=lambda item: (item.get("updated_at") or "", item["id"]), reverse=True
        )

        related_edges = conn.execute(
            "SELECT source_id, target_id, weight, doc_ids, relation_note, "
            "relation_type, relation_checked FROM knowledge_edge "
            "WHERE user_id = ? AND source_kind = 'entity' AND target_kind = 'entity' "
            "AND rel_type = 'co_occur' AND (source_id = ? OR target_id = ?) "
            "ORDER BY weight DESC, id LIMIT 100",
            (user_id, entity_id, entity_id),
        ).fetchall()
        related_entities: list[dict] = []
        for edge in related_edges:
            related_id = (
                int(edge["target_id"])
                if int(edge["source_id"]) == entity_id
                else int(edge["source_id"])
            )
            row = conn.execute(
                "SELECT * FROM knowledge_entity WHERE id = ? AND user_id = ? "
                "AND doc_count >= 1",
                (related_id, user_id),
            ).fetchone()
            if row is None:
                continue
            item = _entity_dict(row)
            item["weight"] = int(edge["weight"] or 0)
            item["relation_note"] = edge["relation_note"]
            item["relation_type"] = edge["relation_type"]
            item["relation_checked"] = int(edge["relation_checked"] or 0)
            try:
                item["doc_ids"] = json.loads(edge["doc_ids"] or "[]")
            except (TypeError, ValueError, json.JSONDecodeError):
                item["doc_ids"] = []
            related_entities.append(item)

    payload = _entity_dict(entity)
    payload["documents"] = documents
    payload["related_entities"] = related_entities
    return payload


@router.get("/docs")
def knowledge_documents(
    user: CurrentUser,
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=100),
    status: str | None = Query(default=None),
):
    if status is not None and status not in _DOC_STATUSES:
        raise HTTPException(status_code=400, detail="不支持的文档状态")
    user_id = int(user["id"])
    where = "user_id = ?"
    params: list[Any] = [user_id]
    if status:
        where += " AND status = ?"
        params.append(status)
    with get_conn() as conn:
        count_row = conn.execute(
            f"SELECT COUNT(*) AS n FROM knowledge_doc WHERE {where}", params
        ).fetchone()
        rows = conn.execute(
            f"SELECT * FROM knowledge_doc WHERE {where} "
            "ORDER BY COALESCE(updated_at, created_at) DESC, id DESC LIMIT ? OFFSET ?",
            [*params, page_size, (page - 1) * page_size],
        ).fetchall()
    return {
        "items": [_row_dict(row) for row in rows],
        "total": int(count_row["n"] if count_row else 0),
        "page": page,
        "page_size": page_size,
    }


@router.get("/docs/{doc_id}")
def knowledge_document_detail(doc_id: int, user: CurrentUser):
    user_id = int(user["id"])
    with get_conn() as conn:
        document = conn.execute(
            "SELECT * FROM knowledge_doc WHERE id = ? AND user_id = ?",
            (doc_id, user_id),
        ).fetchone()
        if document is None:
            raise HTTPException(status_code=404, detail="文档不存在")
        rows = conn.execute(
            "SELECT e.*, k.weight AS mention_count, k.relation_note, "
            "k.relation_type, k.relation_checked FROM knowledge_edge k "
            "JOIN knowledge_entity e ON e.id = k.target_id AND e.user_id = k.user_id "
            "WHERE k.user_id = ? AND k.source_kind = 'doc' AND k.source_id = ? "
            "AND k.target_kind = 'entity' AND k.rel_type = 'mentions' "
            "ORDER BY k.weight DESC, e.id",
            (user_id, doc_id),
        ).fetchall()
    entities = []
    for row in rows:
        item = _entity_dict(row)
        item["mention_count"] = int(row["mention_count"] or 0)
        item["relation_note"] = row["relation_note"]
        item["relation_type"] = row["relation_type"]
        item["relation_checked"] = int(row["relation_checked"] or 0)
        entities.append(item)
    payload = _row_dict(document)
    payload["read_path"] = read_path_for(user_id, payload["rel_path"])
    payload["entities"] = entities
    return payload


@router.post("/reindex")
def knowledge_reindex(user: CurrentUser):
    started, state = start_reindex_user_documents(int(user["id"]))
    return {**state, "started": started}


@router.get("/reindex/status")
def knowledge_reindex_status(user: CurrentUser):
    return get_reindex_status(int(user["id"]))


@router.post("/retry-failed")
def knowledge_retry_failed(user: CurrentUser):
    return retry_failed_documents(int(user["id"]))
