"""LLM-backed semantic filtering for knowledge-graph co-occurrence edges.

This module only returns validated suggestions. Database mutations remain in
``knowledge.ingest_markdown_doc``; upstream calls run outside its short mutation
transaction.
"""

from __future__ import annotations

import asyncio
import json
import os
import threading
from collections.abc import Mapping
from typing import Any

from .llm import chat_completion, close_http_client

RELATION_TYPES = frozenset(
    {"supply_chain", "peer", "same_concept", "macro", "event", "other"}
)
RELATION_BATCH_SIZE = 80
MAX_DOC_CONTEXT_CHARS = 12_000
_TRUE_VALUES = frozenset({"1", "true", "yes", "on"})


def relation_concurrency() -> int:
    """Return the process-wide L3 request limit, clamped to a safe range."""
    try:
        configured = int(os.getenv("MYFUND_KG_RELATION_CONCURRENCY", "3"))
    except (TypeError, ValueError):
        configured = 3
    return max(1, min(5, configured))


_RELATION_LLM_SEMAPHORE = threading.BoundedSemaphore(relation_concurrency())


class RelationJudgmentError(RuntimeError):
    """The relation model failed or returned an invalid/incomplete verdict."""


def relation_backend_key() -> str:
    return os.getenv("MYFUND_KG_RELATION_BACKEND", "flash").strip() or "flash"


def relation_judging_off() -> bool:
    return os.getenv("MYFUND_KG_RELATION_OFF", "").strip().lower() in _TRUE_VALUES


def relation_backend_available(conn, backend_key: str) -> bool:
    """Return whether the selected enabled model has usable connection config."""
    key = str(backend_key or "").strip()
    if not key:
        return False
    try:
        row = conn.execute(
            "SELECT enabled, base_url, api_key FROM model "
            "WHERE (`key` = ? OR backend = ?) "
            "ORDER BY CASE WHEN `key` = ? THEN 0 ELSE 1 END, "
            "is_default DESC, id LIMIT 1",
            (key, key, key),
        ).fetchone()
    except Exception:  # noqa: BLE001 - unavailable schema/model uses L1 fallback
        return False
    return bool(
        row is not None
        and int(row["enabled"] or 0)
        and str(row["base_url"] or "").strip()
        and str(row["api_key"] or "").strip()
    )


def _entity_ref(info: Mapping[str, Any]) -> str:
    ref = str(info.get("ref") or "").strip()
    if not ref:
        raise RelationJudgmentError("候选实体缺少 ref")
    return ref


def _entity_payload(info: Mapping[str, Any]) -> dict[str, str | None]:
    return {
        "ref": _entity_ref(info),
        "entity_type": str(info.get("entity_type") or "").strip(),
        "code": str(info.get("code") or "").strip() or None,
        "name": str(info.get("name") or "").strip(),
    }


def _messages(
    doc_context: str,
    pairs: list[tuple[Mapping[str, Any], Mapping[str, Any], str]],
) -> list[dict[str, str]]:
    pair_payload = [
        {
            "a": _entity_payload(first),
            "b": _entity_payload(second),
            "evidence": str(evidence or "").strip(),
        }
        for first, second, evidence in pairs
    ]
    system = (
        "你是金融知识图谱关系审核器。判断两个实体是否在给定文档中被实质性关联讨论。"
        "只有同一主题、业务、产业链、宏观传导或具体事件中的明确关系才算相关；"
        "仅仅同段出现、并列罗列、榜单比较、格式邻近或证据不足，一律判不相关。"
        "relation_type 只能是 supply_chain、peer、same_concept、macro、event、other。"
        "supply_chain 表示上下游供需，peer 表示同业竞争或可比公司，same_concept 表示同一题材，"
        "macro 表示共同受宏观变量传导，event 表示共同卷入具体事件，other 表示其他明确关系。"
        "相关时 reason 必须是一句简洁中文理由；不相关或无法判断时 related=false，"
        "relation_type 和 reason 必须为 null。confidence 必须是 0 到 1 的数字。"
        "只输出 JSON 数组，不得输出 Markdown、解释或额外字段。每个输入对必须恰好输出一次，"
        "并原样复制实体 ref 到 a、b 字段，保持输入顺序。"
    )
    user_payload = {
        "document_context": str(doc_context or "")[:MAX_DOC_CONTEXT_CHARS],
        "candidate_pairs": pair_payload,
        "output_schema": [
            {
                "a": "entity ref",
                "b": "entity ref",
                "related": True,
                "relation_type": "supply_chain|peer|same_concept|macro|event|other|null",
                "reason": "一句中文理由|null",
                "confidence": 0.0,
            }
        ],
    }
    return [
        {"role": "system", "content": system},
        {
            "role": "user",
            "content": json.dumps(user_payload, ensure_ascii=False),
        },
    ]


def _extract_json_array(content: str) -> str:
    """Extract the first JSON array from common LLM response wrappers."""
    cleaned = str(content or "").strip()
    if cleaned.startswith("```"):
        cleaned = cleaned[3:].lstrip()
        if cleaned[:4].lower() == "json":
            cleaned = cleaned[4:].lstrip()
        if cleaned.endswith("```"):
            cleaned = cleaned[:-3].rstrip()

    array_start = cleaned.find("[")
    array_end = cleaned.rfind("]")
    if array_start >= 0 and array_end >= array_start:
        return cleaned[array_start : array_end + 1]
    return cleaned


def _parse_verdicts(
    content: str,
    pairs: list[tuple[Mapping[str, Any], Mapping[str, Any], str]],
) -> list[dict[str, Any]]:
    try:
        payload = json.loads(_extract_json_array(content))
    except (TypeError, ValueError, json.JSONDecodeError) as exc:
        raise RelationJudgmentError("关系判定结果不是严格 JSON") from exc
    if not isinstance(payload, list) or len(payload) != len(pairs):
        raise RelationJudgmentError("关系判定结果数量与候选对不一致")

    expected = [(_entity_ref(first), _entity_ref(second)) for first, second, _ in pairs]
    by_pair: dict[tuple[str, str], dict[str, Any]] = {}
    for item in payload:
        if not isinstance(item, dict):
            raise RelationJudgmentError("关系判定结果项不是对象")
        pair_key = (str(item.get("a") or "").strip(), str(item.get("b") or "").strip())
        if pair_key not in expected or pair_key in by_pair:
            raise RelationJudgmentError("关系判定结果包含未知或重复实体对")
        related = item.get("related")
        if not isinstance(related, bool):
            raise RelationJudgmentError("related 必须是布尔值")
        confidence = item.get("confidence")
        if isinstance(confidence, bool) or not isinstance(confidence, (int, float)):
            raise RelationJudgmentError("confidence 必须是数字")
        confidence = float(confidence)
        if not 0.0 <= confidence <= 1.0:
            raise RelationJudgmentError("confidence 超出 0 到 1")

        relation_type = item.get("relation_type")
        reason = item.get("reason")
        if related:
            relation_type = str(relation_type or "").strip()
            reason = str(reason or "").strip()
            if relation_type not in RELATION_TYPES:
                raise RelationJudgmentError("relation_type 不在允许枚举中")
            if not reason:
                raise RelationJudgmentError("相关关系缺少中文理由")
        else:
            relation_type = None
            reason = None
        by_pair[pair_key] = {
            "a": pair_key[0],
            "b": pair_key[1],
            "related": related,
            "relation_type": relation_type,
            "reason": reason,
            "confidence": confidence,
        }
    return [by_pair[pair_key] for pair_key in expected]


async def judge_co_occur_pairs(
    backend_key: str,
    doc_context: str,
    pairs: list[tuple[Mapping[str, Any], Mapping[str, Any], str]],
) -> list[dict[str, Any]]:
    """Judge all document candidate pairs, splitting only above 80 pairs."""
    if not pairs:
        return []
    verdicts: list[dict[str, Any]] = []
    for start in range(0, len(pairs), RELATION_BATCH_SIZE):
        batch = pairs[start : start + RELATION_BATCH_SIZE]
        for attempt in range(2):
            response = await chat_completion(
                backend_key,
                _messages(doc_context, batch),
                stream=False,
                temperature=0,
                max_tokens=max(1024, min(8192, len(batch) * 160)),
            )
            try:
                if not isinstance(response, dict):
                    raise RelationJudgmentError("关系判定响应类型无效")
                batch_verdicts = _parse_verdicts(
                    str(response.get("content") or ""), batch
                )
            except RelationJudgmentError:
                if attempt == 1:
                    raise
                continue
            verdicts.extend(batch_verdicts)
            break
    return verdicts


def judge_co_occur_pairs_sync(
    backend_key: str,
    doc_context: str,
    pairs: list[tuple[Mapping[str, Any], Mapping[str, Any], str]],
) -> list[dict[str, Any]]:
    """Run the async judge from a synchronous ingestion worker thread."""

    async def run_and_close() -> list[dict[str, Any]]:
        try:
            return await judge_co_occur_pairs(backend_key, doc_context, pairs)
        finally:
            await close_http_client()

    with _RELATION_LLM_SEMAPHORE:
        loop = asyncio.new_event_loop()
        try:
            return loop.run_until_complete(run_and_close())
        finally:
            loop.run_until_complete(loop.shutdown_asyncgens())
            loop.close()
