# -*- coding: utf-8 -*-
"""P2a embedding shadow：route_example / 题库例句索引，只写审计不改 live dest。

Encoder choice
--------------
设计目标是 BGE-M3 一类中英 dense 检索。本 slice 默认
``hashed_char_ngram_v1``：384 维 feature-hash（汉字 1–3 gram + 拉丁/数字词），
余弦相似度。零额外依赖，CI / 生产不引入 torch、CUDA、sentence-transformers。
``MYBOT_EMBED_ENCODER`` 若写成别的名字，本 slice 仍回退 hashed；审计字段
``encoder`` 留下，方便以后换成 on-box BGE 后做周对照。

Live 路径仍是 KeywordStubBackend / ``classify_mybot_intent``。本模块只在
决策审计 ``answers_json.embed_shadow`` 里双写建议 route / needs_expert /
top-k 分数。P2b 灰区 LLM 见 ``mybot_llm_decision``。P2c 切流见
``mybot_cutover``（独立 ``MYBOT_DECISION_CUTOVER``，默认 off）。
"""
from __future__ import annotations

import hashlib
import logging
import math
import os
import re
import threading
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from .db import get_conn, table_columns
from .route_question_bank import ROUTE_OPTIONS, ROUTE_QUESTION_BANK_V1

logger = logging.getLogger(__name__)

ENCODER_NAME = "hashed_char_ngram_v1"
EMBED_DIM = 384
DEFAULT_TOP_K = 5
_APPROVED_STATUSES = ("accepted", "used_in_train")
_EXPERT_ROUTES = frozenset(
    {
        "expert_research",
        "expert_strategy",
        "expert_factor",
        "expert_watch",
    }
)
_LATIN_TOKEN_RE = re.compile(r"[A-Za-z0-9]+")
_WHITESPACE_RE = re.compile(r"\s+")

_cache_lock = threading.Lock()
_index_cache: dict[str, Any] = {"fingerprint": None, "index": None}


@dataclass(frozen=True)
class EmbedIndexItem:
    text: str
    route: str
    source: str
    example_id: int | None = None
    vector: tuple[float, ...] = ()


@dataclass(frozen=True)
class EmbedIndex:
    items: tuple[EmbedIndexItem, ...]
    encoder: str
    fingerprint: tuple[Any, ...]


@dataclass(frozen=True)
class EmbedSuggestion:
    route: str | None
    needs_expert: bool | None
    destination: str | None
    score: float | None
    top_k: tuple[dict[str, Any], ...]
    encoder: str
    index_size: int
    error: str | None = None

    def as_audit(self, live_destination: str | None = None) -> dict[str, Any]:
        agree: bool | None = None
        live = str(live_destination or "").strip()
        if live and self.destination:
            agree = self.destination == live
        return {
            "route": self.route,
            "needs_expert": self.needs_expert,
            "destination": self.destination,
            "score": self.score,
            "top_k": list(self.top_k),
            "agree_live": agree,
            "encoder": self.encoder,
            "index_size": self.index_size,
            "error": self.error,
        }


def embed_shadow_mode() -> str:
    """``off`` | ``shadow``。``on`` 也当 shadow——P2a 不得切 live。"""
    raw = (os.getenv("MYBOT_EMBED_SHADOW") or "shadow").strip().lower()
    if raw in {"0", "false", "no", "off"}:
        return "off"
    if raw in {"1", "true", "yes", "on", "shadow"}:
        return "shadow"
    logger.warning("unknown MYBOT_EMBED_SHADOW=%r; treating as shadow", raw)
    return "shadow"


def embed_shadow_enabled() -> bool:
    return embed_shadow_mode() == "shadow"


def embed_encoder_name() -> str:
    raw = (os.getenv("MYBOT_EMBED_ENCODER") or ENCODER_NAME).strip()
    if raw and raw != ENCODER_NAME:
        logger.warning(
            "MYBOT_EMBED_ENCODER=%r not shipped; using %s", raw, ENCODER_NAME
        )
    return ENCODER_NAME


def embed_top_k() -> int:
    raw = os.getenv("MYBOT_EMBED_TOP_K")
    if raw is None or not str(raw).strip():
        return DEFAULT_TOP_K
    try:
        return max(1, min(20, int(raw)))
    except (TypeError, ValueError):
        logger.warning("invalid MYBOT_EMBED_TOP_K=%r; using default", raw)
        return DEFAULT_TOP_K


def embed_index_sources() -> tuple[str, ...]:
    raw = (os.getenv("MYBOT_EMBED_INDEX_SOURCES") or "route_example,question_bank").strip()
    parts = tuple(item.strip() for item in raw.split(",") if item.strip())
    allowed = {"route_example", "question_bank"}
    return tuple(item for item in parts if item in allowed)


def reset_embed_index() -> None:
    """测试 / 管理台接受样例后丢掉内存索引。"""
    with _cache_lock:
        _index_cache["fingerprint"] = None
        _index_cache["index"] = None


def normalize_embed_text(text: str) -> str:
    return _WHITESPACE_RE.sub(" ", (text or "").strip()).lower()


def encode_text(text: str, *, dim: int = EMBED_DIM) -> tuple[float, ...]:
    """汉字 n-gram + 拉丁/数字词 → L2 归一化稠密向量。空串返回全零。"""
    normalized = normalize_embed_text(text)
    vec = [0.0] * int(dim)
    if not normalized:
        return tuple(vec)
    for gram in _iter_features(normalized):
        digest = hashlib.blake2b(gram.encode("utf-8"), digest_size=8).digest()
        hashed = int.from_bytes(digest, "little")
        idx = hashed % int(dim)
        sign = 1.0 if (hashed >> 1) & 1 else -1.0
        vec[idx] += sign
    norm = math.sqrt(sum(value * value for value in vec))
    if norm <= 0.0:
        return tuple(vec)
    return tuple(value / norm for value in vec)


def cosine_similarity(left: Sequence[float], right: Sequence[float]) -> float:
    if not left or not right or len(left) != len(right):
        return 0.0
    return float(sum(a * b for a, b in zip(left, right)))


def load_embed_utterances() -> list[EmbedIndexItem]:
    """已批准 route_example +（若已接线）题库 option.examples。"""
    items: list[EmbedIndexItem] = []
    seen: set[tuple[str, str, str]] = set()
    sources = embed_index_sources()
    if "route_example" in sources:
        for item in _load_route_example_utterances():
            key = (item.source, item.route, item.text)
            if key in seen:
                continue
            seen.add(key)
            items.append(item)
    if "question_bank" in sources:
        for item in _load_bank_utterances():
            key = (item.source, item.route, item.text)
            if key in seen:
                continue
            seen.add(key)
            items.append(item)
    return items


def build_embed_index(
    utterances: Sequence[EmbedIndexItem] | None = None,
) -> EmbedIndex:
    encoder = embed_encoder_name()
    rows = list(utterances) if utterances is not None else load_embed_utterances()
    packed: list[EmbedIndexItem] = []
    for item in rows:
        text = normalize_embed_text(item.text)
        route = str(item.route or "").strip()
        if not text or route not in ROUTE_OPTIONS:
            continue
        packed.append(
            EmbedIndexItem(
                text=text,
                route=route,
                source=str(item.source or "route_example"),
                example_id=item.example_id,
                vector=encode_text(text),
            )
        )
    fingerprint = _index_fingerprint()
    return EmbedIndex(
        items=tuple(packed),
        encoder=encoder,
        fingerprint=fingerprint,
    )


def get_embed_index() -> EmbedIndex:
    fingerprint = _index_fingerprint()
    with _cache_lock:
        cached = _index_cache.get("index")
        if (
            isinstance(cached, EmbedIndex)
            and _index_cache.get("fingerprint") == fingerprint
        ):
            return cached
    built = build_embed_index()
    with _cache_lock:
        _index_cache["fingerprint"] = built.fingerprint
        _index_cache["index"] = built
    return built


def suggest_embed_route(
    text: str,
    *,
    index: EmbedIndex | None = None,
    top_k: int | None = None,
) -> EmbedSuggestion:
    """查询 top-k。空索引 / 编码失败只填 error，不抛。"""
    encoder = embed_encoder_name()
    k = int(top_k) if top_k is not None else embed_top_k()
    try:
        resolved = index if index is not None else get_embed_index()
    except Exception:  # noqa: BLE001 - 索引失败不得挡 live
        logger.exception("embed index unavailable")
        return EmbedSuggestion(
            route=None,
            needs_expert=None,
            destination=None,
            score=None,
            top_k=(),
            encoder=encoder,
            index_size=0,
            error="unavailable",
        )
    if not resolved.items:
        return EmbedSuggestion(
            route=None,
            needs_expert=None,
            destination=None,
            score=None,
            top_k=(),
            encoder=resolved.encoder or encoder,
            index_size=0,
            error="empty_index",
        )
    try:
        query = encode_text(text)
    except Exception:  # noqa: BLE001 - 编码器挂了仍走 keyword
        logger.exception("embed encoder failed")
        return EmbedSuggestion(
            route=None,
            needs_expert=None,
            destination=None,
            score=None,
            top_k=(),
            encoder=resolved.encoder or encoder,
            index_size=len(resolved.items),
            error="encoder_fail",
        )
    if not any(query):
        return EmbedSuggestion(
            route=None,
            needs_expert=None,
            destination=None,
            score=None,
            top_k=(),
            encoder=resolved.encoder or encoder,
            index_size=len(resolved.items),
            error="empty_query",
        )
    ranked: list[tuple[float, EmbedIndexItem]] = []
    for item in resolved.items:
        score = cosine_similarity(query, item.vector)
        ranked.append((score, item))
    ranked.sort(key=lambda pair: (-pair[0], pair[1].route, pair[1].text))
    hits = ranked[: max(1, k)]
    top_payload = tuple(
        {
            "route": item.route,
            "score": round(float(score), 6),
            "source": item.source,
            "text": item.text[:80],
        }
        for score, item in hits
    )
    winner = hits[0][1]
    score = round(float(hits[0][0]), 6)
    needs = winner.route in _EXPERT_ROUTES
    destination = "expert" if needs else "local"
    return EmbedSuggestion(
        route=winner.route,
        needs_expert=needs,
        destination=destination,
        score=score,
        top_k=top_payload,
        encoder=resolved.encoder or encoder,
        index_size=len(resolved.items),
        error=None,
    )


def attach_embed_shadow(
    answers: Mapping[str, Any],
    text: str,
    *,
    live_destination: str | None = None,
) -> dict[str, Any]:
    """把 embed 建议并进 answers_json。开关关闭则原样返回。永不抛。"""
    payload = dict(answers)
    if not embed_shadow_enabled():
        return payload
    try:
        suggestion = suggest_embed_route(text)
        payload["embed_shadow"] = suggestion.as_audit(live_destination)
    except Exception:  # noqa: BLE001 - 影子层失败只记 error
        logger.exception("embed shadow attach failed")
        payload["embed_shadow"] = EmbedSuggestion(
            route=None,
            needs_expert=None,
            destination=None,
            score=None,
            top_k=(),
            encoder=embed_encoder_name(),
            index_size=0,
            error="unavailable",
        ).as_audit(live_destination)
    return payload


def _iter_features(text: str) -> list[str]:
    features: list[str] = []
    compact = text.replace(" ", "")
    for n in (1, 2, 3):
        if len(compact) < n:
            continue
        for idx in range(len(compact) - n + 1):
            features.append(compact[idx : idx + n])
    features.extend(f"w:{token}" for token in _LATIN_TOKEN_RE.findall(text))
    return features


def _load_route_example_utterances() -> list[EmbedIndexItem]:
    try:
        with get_conn() as conn:
            if not table_columns(conn, "route_example"):
                return []
            placeholders = ",".join("?" for _ in _APPROVED_STATUSES)
            rows = conn.execute(
                "SELECT id, text, gold_route, status FROM route_example "
                f"WHERE status IN ({placeholders}) ORDER BY id ASC",
                _APPROVED_STATUSES,
            ).fetchall()
    except Exception:  # noqa: BLE001 - 缺表只当空索引
        logger.exception("load approved route_example for embed index failed")
        return []
    items: list[EmbedIndexItem] = []
    for row in rows:
        text = normalize_embed_text(str(row["text"] or ""))
        route = str(row["gold_route"] or "").strip()
        if not text or route not in ROUTE_OPTIONS:
            continue
        try:
            example_id = int(row["id"])
        except (TypeError, ValueError):
            example_id = None
        items.append(
            EmbedIndexItem(
                text=text,
                route=route,
                source="route_example",
                example_id=example_id,
            )
        )
    return items


def _load_bank_utterances() -> list[EmbedIndexItem]:
    bank: Mapping[str, Any] | None = None
    try:
        from .mybot_route_bank import load_published_route_bank

        bank = load_published_route_bank()
    except Exception:  # noqa: BLE001 - 题库读失败回退种子 examples
        logger.exception("load published route bank for embed index failed")
        bank = None
    if not isinstance(bank, Mapping):
        bank = ROUTE_QUESTION_BANK_V1
    route_q = None
    for item in bank.get("questions") or []:
        if isinstance(item, Mapping) and item.get("id") == "route":
            route_q = item
            break
    if not isinstance(route_q, Mapping):
        return []
    items: list[EmbedIndexItem] = []
    for opt in route_q.get("options") or []:
        if not isinstance(opt, Mapping):
            continue
        route = str(opt.get("id") or "").strip()
        if route not in ROUTE_OPTIONS:
            continue
        for example in opt.get("examples") or []:
            text = normalize_embed_text(str(example or ""))
            if not text:
                continue
            items.append(
                EmbedIndexItem(
                    text=text,
                    route=route,
                    source="question_bank",
                )
            )
    return items


def _example_stats() -> tuple[int, int]:
    try:
        with get_conn() as conn:
            if not table_columns(conn, "route_example"):
                return (0, 0)
            placeholders = ",".join("?" for _ in _APPROVED_STATUSES)
            row = conn.execute(
                f"SELECT COUNT(*) AS n, COALESCE(MAX(id), 0) AS mx "
                f"FROM route_example WHERE status IN ({placeholders})",
                _APPROVED_STATUSES,
            ).fetchone()
    except Exception:  # noqa: BLE001 - 指纹失败则强制重建
        logger.exception("embed index fingerprint query failed")
        return (-1, -1)
    if row is None:
        return (0, 0)
    try:
        return (int(row["n"]), int(row["mx"]))
    except (TypeError, ValueError, KeyError):
        return (0, 0)


def _index_fingerprint() -> tuple[Any, ...]:
    count, max_id = _example_stats()
    return (
        embed_encoder_name(),
        embed_index_sources(),
        count,
        max_id,
    )
