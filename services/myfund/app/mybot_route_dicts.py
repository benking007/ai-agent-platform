# -*- coding: utf-8 -*-
"""Bot 决策路由词表：关键词 / 纠偏触发词入库 + 短缓存。

在线匹配只读 ``route_keyword`` / ``route_trigger``。
``SEED_*`` 仅供 ensure / 迁移空表冷启动一次，不是运行时真源。
口误「麦放」不得进入种子。
"""
from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

from .db import _is_mysql_conn, get_conn, table_columns
from .route_question_bank import ROUTE_OPTIONS

logger = logging.getLogger(__name__)

CACHE_TTL_SEC = 5.0
MATCH_TYPES = ("contains", "regex")
KEYWORD_DESTINATIONS = ("local", "expert")
KEYWORD_GROUPS = (
    "expert_explicit",
    "expert_deep",
    "expert_strategy",
    "expert_stock_pick",
    "holdings",
    "watchlist",
    "kline",
    "daily_basic",
    "quote",
    "index",
)
TRIGGER_GROUPS = (
    "correction_downgrade",
    "correction_strategy",
    "correction_factor",
    "correction_research",
    "correction_explicit_expert",
    "correction_lookup",
    "jev_strategy",
    "jev_factor",
    "jev_watch",
)
CORRECTION_GROUP_ORDER = (
    "correction_downgrade",
    "correction_strategy",
    "correction_factor",
    "correction_research",
    "correction_explicit_expert",
)


def _keyword_rows(
    group_name: str,
    match_type: str,
    destination: str,
    intent: str,
    reason: str,
    patterns: Sequence[str],
) -> tuple[dict[str, Any], ...]:
    rows = []
    for index, pattern in enumerate(patterns):
        rows.append(
            {
                "group_name": group_name,
                "pattern": pattern,
                "match_type": match_type,
                "destination": destination,
                "intent": intent,
                "reason": reason,
                "priority": index,
                "source": "seed",
            }
        )
    return tuple(rows)


def _trigger_rows(
    group_name: str,
    gold_route: str,
    source: str,
    patterns: Sequence[str],
) -> tuple[dict[str, Any], ...]:
    rows = []
    for index, pattern in enumerate(patterns):
        rows.append(
            {
                "group_name": group_name,
                "pattern": pattern,
                "match_type": "contains",
                "gold_route": gold_route,
                "source": source,
                "priority": index,
            }
        )
    return tuple(rows)


# 种子快照：只在空表时写入。改在线词表请走 admin，不要再扩这些常量当运行时表。
SEED_ROUTE_KEYWORDS: tuple[dict[str, Any], ...] = (
    *_keyword_rows(
        "expert_explicit",
        "contains",
        "expert",
        "expert",
        "explicit_expert",
        (
            "专家",
            "叫专家",
            "请专家",
            "expertcall",
            "expert call",
            "深度分析",
            "深入研究",
            "全面分析",
            "详细分析",
            "深度研报",
            "写一份",
            "出一份",
            "研报",
            "投资报告",
            "尽调",
        ),
    ),
    *_keyword_rows(
        "expert_deep",
        "contains",
        "expert",
        "expert",
        "deep_work",
        (
            "复盘",
            "扫描全市场",
            "多因子",
            "因子",
            "factor",
            "自动化策略",
            "自动化",
            "automation",
            "技术分析",
            "stock_pick",
            "review",
            "盯盘",
            "盯着",
            "提醒",
            "定时",
        ),
    ),
    *_keyword_rows(
        "expert_strategy",
        "regex",
        "expert",
        "expert",
        "deep_work",
        (r"(做|建|创|写|定|配).{0,8}策略|策略.{0,6}(做|建|创|写|自动化)",),
    ),
    *_keyword_rows(
        "expert_stock_pick",
        "regex",
        "expert",
        "expert",
        "deep_work",
        (r"(?<!自)选股",),
    ),
    *_keyword_rows(
        "holdings",
        "contains",
        "local",
        "holdings",
        "holdings",
        (
            "持仓",
            "仓位",
            "我的持仓",
            "我的仓位",
            "看仓位",
            "持仓怎么样",
            "我的股票",
            "我的基金",
            "my holdings",
        ),
    ),
    *_keyword_rows(
        "watchlist",
        "contains",
        "local",
        "watchlist",
        "watchlist",
        ("自选", "关注列表", "自选股", "我的自选", "watchlist"),
    ),
    *_keyword_rows(
        "quote",
        "contains",
        "local",
        "quote",
        "quote",
        (
            "行情",
            "现价",
            "多少钱",
            "报价",
            "涨跌",
            "盘口",
            "股价",
            "最新价",
            "现价多少",
            "查个价",
            "查一下价",
        ),
    ),
    *_keyword_rows(
        "kline",
        "contains",
        "local",
        "kline",
        "kline",
        # 仅保留大小写折叠后的一种写法。MySQL utf8mb4_unicode_ci + PADSPACE
        # 下 (kline, 日k)/(kline, 日K) 会撞 UNIQUE，半截种子会丢掉后续组。
        ("日线", "日k", "k线", "kline"),
    ),
    *_keyword_rows(
        "daily_basic",
        "contains",
        "local",
        "daily_basic",
        "daily_basic",
        ("估值", "市盈率", "市净率", "换手", "总市值", "流通市值", " pe", " pb", "pe ", "pb "),
    ),
    *_keyword_rows(
        "index",
        "contains",
        "local",
        "quote",
        "quote",
        ("大盘", "上证", "深成", "创业板指", "指数行情"),
    ),
)

SEED_ROUTE_TRIGGERS: tuple[dict[str, Any], ...] = (
    *_trigger_rows(
        "correction_downgrade",
        "local_chat",
        "user_correct",
        ("不用专家", "本地查一下就行", "这其实本地就行", "本地就行"),
    ),
    *_trigger_rows(
        "correction_strategy",
        "expert_strategy",
        "user_correct",
        ("这种该走自动化", "帮我做成策略"),
    ),
    *_trigger_rows(
        "correction_factor",
        "expert_factor",
        "user_correct",
        ("这个要做因子",),
    ),
    *_trigger_rows(
        "correction_research",
        "expert_research",
        "user_correct",
        ("找专家", "要深度分析", "这种该出研报", "这该专家处理", "这该专家"),
    ),
    *_trigger_rows(
        "correction_explicit_expert",
        "expert_research",
        "explicit_expert",
        ("请专家",),
    ),
    *_trigger_rows(
        "correction_lookup",
        "local_lookup",
        "user_correct",
        ("现价", "行情", "仓位", "持仓", "自选", "日线", "估值", "多少钱", "报价"),
    ),
    *_trigger_rows(
        "jev_strategy",
        "expert_strategy",
        "keyword_stub",
        ("策略", "自动化", "做成策略"),
    ),
    *_trigger_rows(
        "jev_factor",
        "expert_factor",
        "keyword_stub",
        ("因子", "选股", "复盘", "stock_pick", "review"),
    ),
    *_trigger_rows(
        "jev_watch",
        "expert_watch",
        "keyword_stub",
        ("盯盘", "盯着", "提醒我", "提醒", "定时"),
    ),
)

_SQLITE_KEYWORD_DDL = """
CREATE TABLE IF NOT EXISTS route_keyword (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    group_name      TEXT NOT NULL,
    pattern         TEXT NOT NULL,
    match_type      TEXT NOT NULL DEFAULT 'contains',
    destination     TEXT NOT NULL,
    intent          TEXT NOT NULL,
    reason          TEXT NOT NULL,
    enabled         INTEGER NOT NULL DEFAULT 1,
    priority        INTEGER NOT NULL DEFAULT 0,
    source          TEXT NOT NULL DEFAULT 'seed',
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (group_name, pattern)
);
CREATE INDEX IF NOT EXISTS idx_route_keyword_group
    ON route_keyword(group_name, enabled, priority, id);
"""

_MYSQL_KEYWORD_DDL = (
    "CREATE TABLE IF NOT EXISTS route_keyword ("
    "id BIGINT NOT NULL AUTO_INCREMENT, "
    "group_name VARCHAR(64) NOT NULL, "
    "pattern VARCHAR(255) NOT NULL, "
    "match_type VARCHAR(16) NOT NULL DEFAULT 'contains', "
    "destination VARCHAR(16) NOT NULL, "
    "intent VARCHAR(32) NOT NULL, "
    "reason VARCHAR(64) NOT NULL, "
    "enabled TINYINT(1) NOT NULL DEFAULT 1, "
    "priority INT NOT NULL DEFAULT 0, "
    "source VARCHAR(32) NOT NULL DEFAULT 'seed', "
    "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
    "updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP, "
    "PRIMARY KEY (id), "
    "UNIQUE KEY uq_route_keyword_group_pattern (group_name, pattern), "
    "KEY idx_route_keyword_group (group_name, enabled, priority, id)"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
)

_SQLITE_TRIGGER_DDL = """
CREATE TABLE IF NOT EXISTS route_trigger (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    group_name      TEXT NOT NULL,
    pattern         TEXT NOT NULL,
    match_type      TEXT NOT NULL DEFAULT 'contains',
    gold_route      TEXT NOT NULL,
    source          TEXT NOT NULL DEFAULT 'user_correct',
    enabled         INTEGER NOT NULL DEFAULT 1,
    priority        INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at      TEXT NOT NULL DEFAULT (datetime('now')),
    UNIQUE (group_name, pattern)
);
CREATE INDEX IF NOT EXISTS idx_route_trigger_group
    ON route_trigger(group_name, enabled, priority, id);
"""

_MYSQL_TRIGGER_DDL = (
    "CREATE TABLE IF NOT EXISTS route_trigger ("
    "id BIGINT NOT NULL AUTO_INCREMENT, "
    "group_name VARCHAR(64) NOT NULL, "
    "pattern VARCHAR(255) NOT NULL, "
    "match_type VARCHAR(16) NOT NULL DEFAULT 'contains', "
    "gold_route VARCHAR(32) NOT NULL, "
    "source VARCHAR(32) NOT NULL DEFAULT 'user_correct', "
    "enabled TINYINT(1) NOT NULL DEFAULT 1, "
    "priority INT NOT NULL DEFAULT 0, "
    "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
    "updated_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP, "
    "PRIMARY KEY (id), "
    "UNIQUE KEY uq_route_trigger_group_pattern (group_name, pattern), "
    "KEY idx_route_trigger_group (group_name, enabled, priority, id)"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
)

_cache_lock = threading.Lock()
_cache: dict[str, Any] = {
    "keywords": None,
    "triggers": None,
    "expires": 0.0,
    "gen": 0,
}


@dataclass(frozen=True)
class PatternGroup:
    """一组已启用 pattern，供运行时匹配。"""

    name: str
    needles: tuple[str, ...] = ()
    regexes: tuple[re.Pattern[str], ...] = ()
    destination: str = ""
    intent: str = ""
    reason: str = ""
    gold_route: str = ""
    source: str = ""

    def matches(self, lowered: str, original: str) -> bool:
        if any(needle and needle in lowered for needle in self.needles):
            return True
        return any(rx.search(original) for rx in self.regexes)


def invalidate_route_dict_cache() -> None:
    with _cache_lock:
        _cache["keywords"] = None
        _cache["triggers"] = None
        _cache["expires"] = 0.0
        _cache["gen"] = int(_cache["gen"]) + 1


def ensure_route_dicts_schema(conn=None) -> None:
    """幂等建词表；仅当表为空时种入 SEED_*（一次冷启动）。"""

    def apply(owned) -> None:
        created = False
        if not table_columns(owned, "route_keyword"):
            try:
                if _is_mysql_conn(owned):
                    owned.execute(_MYSQL_KEYWORD_DDL)
                else:
                    owned.executescript(_SQLITE_KEYWORD_DDL)
                created = True
            except Exception as exc:  # noqa: BLE001 - 缺表则运行时 fail closed
                logger.warning("route_keyword table unavailable: %s", exc)
        if not table_columns(owned, "route_trigger"):
            try:
                if _is_mysql_conn(owned):
                    owned.execute(_MYSQL_TRIGGER_DDL)
                else:
                    owned.executescript(_SQLITE_TRIGGER_DDL)
                created = True
            except Exception as exc:  # noqa: BLE001
                logger.warning("route_trigger table unavailable: %s", exc)
        _seed_if_empty(owned)
        if created:
            invalidate_route_dict_cache()

    if conn is not None:
        apply(conn)
        return
    with get_conn() as owned:
        apply(owned)


def _mysql_ci_key(group_name: str, pattern: str) -> tuple[str, str]:
    """utf8mb4_unicode_ci 大小写不敏感，PADSPACE 忽略尾随空格。"""
    return (group_name.casefold(), pattern.casefold().rstrip(" "))


def _unique_seed_items(items: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    seen: set[tuple[str, str]] = set()
    unique: list[dict[str, Any]] = []
    for item in items:
        pattern = str(item.get("pattern") or "")
        if "麦放" in pattern:
            continue
        key = _mysql_ci_key(str(item.get("group_name") or ""), pattern)
        if not key[0] or not key[1] or key in seen:
            continue
        seen.add(key)
        unique.append(dict(item))
    return unique


def _present_groups(conn, table: str) -> set[str]:
    if not table_columns(conn, table):
        return set()
    rows = conn.execute(f"SELECT DISTINCT group_name FROM {table}").fetchall()
    names: set[str] = set()
    for row in rows:
        name = row["group_name"] if hasattr(row, "keys") else row[0]
        if name:
            names.add(str(name))
    return names


def _seed_if_empty(conn) -> None:
    """空表冷启动；已有部分组时只补缺失组。INSERT OR IGNORE 防止 UNIQUE 半截提交。"""
    seeded = False
    if table_columns(conn, "route_keyword"):
        present = _present_groups(conn, "route_keyword")
        missing = [
            item
            for item in _unique_seed_items(SEED_ROUTE_KEYWORDS)
            if item["group_name"] not in present
        ]
        for item in missing:
            conn.execute(
                "INSERT OR IGNORE INTO route_keyword "
                "(group_name, pattern, match_type, destination, intent, reason, "
                "enabled, priority, source) VALUES (?, ?, ?, ?, ?, ?, 1, ?, ?)",
                (
                    item["group_name"],
                    item["pattern"],
                    item["match_type"],
                    item["destination"],
                    item["intent"],
                    item["reason"],
                    int(item.get("priority") or 0),
                    item.get("source") or "seed",
                ),
            )
        if missing:
            seeded = True
            logger.info(
                "seeded route_keyword groups: %s",
                sorted({item["group_name"] for item in missing}),
            )
    if table_columns(conn, "route_trigger"):
        present = _present_groups(conn, "route_trigger")
        missing = [
            item
            for item in _unique_seed_items(SEED_ROUTE_TRIGGERS)
            if item["group_name"] not in present
        ]
        for item in missing:
            conn.execute(
                "INSERT OR IGNORE INTO route_trigger "
                "(group_name, pattern, match_type, gold_route, source, "
                "enabled, priority) VALUES (?, ?, ?, ?, ?, 1, ?)",
                (
                    item["group_name"],
                    item["pattern"],
                    item["match_type"],
                    item["gold_route"],
                    item["source"],
                    int(item.get("priority") or 0),
                ),
            )
        if missing:
            seeded = True
            logger.info(
                "seeded route_trigger groups: %s",
                sorted({item["group_name"] for item in missing}),
            )
    if seeded:
        invalidate_route_dict_cache()


def _compile_group(
    name: str,
    rows: Sequence[Mapping[str, Any]],
    *,
    extra: Mapping[str, str] | None = None,
) -> PatternGroup:
    needles: list[str] = []
    regexes: list[re.Pattern[str]] = []
    extra_fields = dict(extra or {})
    for row in rows:
        pattern = str(row.get("pattern") or "")
        if not pattern:
            continue
        match_type = str(row.get("match_type") or "contains")
        if match_type == "regex":
            try:
                regexes.append(re.compile(pattern))
            except re.error as exc:
                logger.warning(
                    "skip invalid route regex group=%s pattern=%r: %s",
                    name,
                    pattern,
                    exc,
                )
            continue
        needles.append(pattern.lower())
        if not extra_fields.get("destination") and row.get("destination"):
            extra_fields["destination"] = str(row["destination"])
            extra_fields["intent"] = str(row.get("intent") or "")
            extra_fields["reason"] = str(row.get("reason") or "")
        if not extra_fields.get("gold_route") and row.get("gold_route"):
            extra_fields["gold_route"] = str(row["gold_route"])
            extra_fields["source"] = str(row.get("source") or "")
    return PatternGroup(
        name=name,
        needles=tuple(needles),
        regexes=tuple(regexes),
        destination=str(extra_fields.get("destination") or ""),
        intent=str(extra_fields.get("intent") or ""),
        reason=str(extra_fields.get("reason") or ""),
        gold_route=str(extra_fields.get("gold_route") or ""),
        source=str(extra_fields.get("source") or ""),
    )


def _load_keyword_groups() -> dict[str, PatternGroup]:
    with get_conn() as conn:
        ensure_route_dicts_schema(conn)
        if not table_columns(conn, "route_keyword"):
            logger.error("route_keyword missing; classify fail-closed to local/unclassified")
            return {}
        rows = conn.execute(
            "SELECT group_name, pattern, match_type, destination, intent, reason "
            "FROM route_keyword WHERE enabled = 1 "
            "ORDER BY group_name, priority ASC, id ASC"
        ).fetchall()
    grouped: dict[str, list[Mapping[str, Any]]] = {}
    for row in rows:
        item = dict(row)
        grouped.setdefault(str(item["group_name"]), []).append(item)
    return {name: _compile_group(name, items) for name, items in grouped.items()}


def _load_trigger_groups() -> dict[str, PatternGroup]:
    with get_conn() as conn:
        ensure_route_dicts_schema(conn)
        if not table_columns(conn, "route_trigger"):
            logger.error("route_trigger missing; correction/jev hints fail-closed")
            return {}
        rows = conn.execute(
            "SELECT group_name, pattern, match_type, gold_route, source "
            "FROM route_trigger WHERE enabled = 1 "
            "ORDER BY group_name, priority ASC, id ASC"
        ).fetchall()
    grouped: dict[str, list[Mapping[str, Any]]] = {}
    for row in rows:
        item = dict(row)
        grouped.setdefault(str(item["group_name"]), []).append(item)
    return {name: _compile_group(name, items) for name, items in grouped.items()}


def load_keyword_groups(*, force: bool = False) -> dict[str, PatternGroup]:
    now = time.monotonic()
    with _cache_lock:
        cached = _cache["keywords"]
        if not force and cached is not None and now < float(_cache["expires"]):
            return cached
    loaded = _load_keyword_groups()
    with _cache_lock:
        _cache["keywords"] = loaded
        _cache["expires"] = time.monotonic() + CACHE_TTL_SEC
    return loaded


def load_trigger_groups(*, force: bool = False) -> dict[str, PatternGroup]:
    now = time.monotonic()
    with _cache_lock:
        cached = _cache["triggers"]
        if not force and cached is not None and now < float(_cache["expires"]):
            return cached
    loaded = _load_trigger_groups()
    with _cache_lock:
        _cache["triggers"] = loaded
        _cache["expires"] = time.monotonic() + CACHE_TTL_SEC
    return loaded


def keyword_group(name: str) -> PatternGroup:
    return load_keyword_groups().get(name) or PatternGroup(name=name)


def trigger_group(name: str) -> PatternGroup:
    return load_trigger_groups().get(name) or PatternGroup(name=name)


def contains_group(text: str, group: PatternGroup | str) -> bool:
    lowered = (text or "").lower()
    bundle = keyword_group(group) if isinstance(group, str) else group
    return bundle.matches(lowered, text or "")


def group_needles(name: str, *, kind: str = "keyword") -> tuple[str, ...]:
    bundle = keyword_group(name) if kind == "keyword" else trigger_group(name)
    return bundle.needles


def detect_trigger_hit(text: str) -> tuple[str, str, str] | None:
    """按纠偏组顺序匹配。返回 (gold_route, source, trigger) 或 None。"""
    message = (text or "").strip()
    if not message:
        return None
    groups = load_trigger_groups()
    for name in CORRECTION_GROUP_ORDER:
        bundle = groups.get(name)
        if bundle is None:
            continue
        for needle in bundle.needles:
            if needle and needle in message:
                return bundle.gold_route, bundle.source, needle
        for rx in bundle.regexes:
            hit = rx.search(message)
            if hit:
                return bundle.gold_route, bundle.source, hit.group(0)
    return None


def _row_enabled(value: Any) -> bool:
    return value not in {0, "0", False, "false", None}


def _keyword_to_dict(row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "group_name": str(row["group_name"] or ""),
        "pattern": str(row["pattern"] or ""),
        "match_type": str(row["match_type"] or "contains"),
        "destination": str(row["destination"] or ""),
        "intent": str(row["intent"] or ""),
        "reason": str(row["reason"] or ""),
        "enabled": _row_enabled(row["enabled"]),
        "priority": int(row["priority"] or 0),
        "source": str(row["source"] or ""),
        "created_at": str(row["created_at"] or ""),
        "updated_at": str(row["updated_at"] or ""),
    }


def _trigger_to_dict(row) -> dict[str, Any]:
    return {
        "id": int(row["id"]),
        "group_name": str(row["group_name"] or ""),
        "pattern": str(row["pattern"] or ""),
        "match_type": str(row["match_type"] or "contains"),
        "gold_route": str(row["gold_route"] or ""),
        "source": str(row["source"] or ""),
        "enabled": _row_enabled(row["enabled"]),
        "priority": int(row["priority"] or 0),
        "created_at": str(row["created_at"] or ""),
        "updated_at": str(row["updated_at"] or ""),
    }


def route_dict_meta() -> dict[str, Any]:
    return {
        "keyword_groups": list(KEYWORD_GROUPS),
        "trigger_groups": list(TRIGGER_GROUPS),
        "match_types": list(MATCH_TYPES),
        "destinations": list(KEYWORD_DESTINATIONS),
        "gold_routes": list(ROUTE_OPTIONS),
    }


def list_route_keywords(
    *,
    group_name: str | None = None,
    enabled: bool | None = None,
) -> dict[str, Any]:
    where = ["1=1"]
    params: list[Any] = []
    if group_name:
        where.append("group_name = ?")
        params.append(str(group_name))
    if enabled is not None:
        where.append("enabled = ?")
        params.append(1 if enabled else 0)
    clause = " AND ".join(where)
    with get_conn() as conn:
        ensure_route_dicts_schema(conn)
        if not table_columns(conn, "route_keyword"):
            return {"items": []}
        rows = conn.execute(
            "SELECT id, group_name, pattern, match_type, destination, intent, "
            f"reason, enabled, priority, source, created_at, updated_at "
            f"FROM route_keyword WHERE {clause} "
            "ORDER BY group_name, priority ASC, id ASC",
            params,
        ).fetchall()
    return {"items": [_keyword_to_dict(row) for row in rows]}


def list_route_triggers(
    *,
    group_name: str | None = None,
    enabled: bool | None = None,
) -> dict[str, Any]:
    where = ["1=1"]
    params: list[Any] = []
    if group_name:
        where.append("group_name = ?")
        params.append(str(group_name))
    if enabled is not None:
        where.append("enabled = ?")
        params.append(1 if enabled else 0)
    clause = " AND ".join(where)
    with get_conn() as conn:
        ensure_route_dicts_schema(conn)
        if not table_columns(conn, "route_trigger"):
            return {"items": []}
        rows = conn.execute(
            "SELECT id, group_name, pattern, match_type, gold_route, source, "
            f"enabled, priority, created_at, updated_at "
            f"FROM route_trigger WHERE {clause} "
            "ORDER BY group_name, priority ASC, id ASC",
            params,
        ).fetchall()
    return {"items": [_trigger_to_dict(row) for row in rows]}


def _validate_keyword_payload(payload: Mapping[str, Any], *, partial: bool = False) -> dict[str, Any]:
    data = dict(payload)
    if not partial or "group_name" in data:
        group = str(data.get("group_name") or "").strip()
        if group not in KEYWORD_GROUPS:
            raise ValueError(f"unsupported keyword group: {group}")
        data["group_name"] = group
    if not partial or "pattern" in data:
        pattern = str(data.get("pattern") or "").strip()
        if not pattern or len(pattern) > 255:
            raise ValueError("pattern must be 1..255 chars")
        if "麦放" in pattern:
            raise ValueError("「麦放」不是产品语义，不能写入路由词表")
        data["pattern"] = pattern
    if not partial or "match_type" in data:
        match_type = str(data.get("match_type") or "contains").strip()
        if match_type not in MATCH_TYPES:
            raise ValueError("match_type must be contains or regex")
        if match_type == "regex":
            re.compile(str(data.get("pattern") or ""))
        data["match_type"] = match_type
    if not partial or "destination" in data:
        dest = str(data.get("destination") or "").strip()
        if dest not in KEYWORD_DESTINATIONS:
            raise ValueError("destination must be local or expert")
        data["destination"] = dest
    if not partial or "intent" in data:
        intent = str(data.get("intent") or "").strip()
        if not intent:
            raise ValueError("intent is required")
        data["intent"] = intent
    if not partial or "reason" in data:
        reason = str(data.get("reason") or "").strip()
        if not reason:
            raise ValueError("reason is required")
        data["reason"] = reason
    if "enabled" in data:
        data["enabled"] = 1 if data.get("enabled") else 0
    if "priority" in data and data["priority"] is not None:
        data["priority"] = int(data["priority"])
    return data


def _validate_trigger_payload(payload: Mapping[str, Any], *, partial: bool = False) -> dict[str, Any]:
    data = dict(payload)
    if not partial or "group_name" in data:
        group = str(data.get("group_name") or "").strip()
        if group not in TRIGGER_GROUPS:
            raise ValueError(f"unsupported trigger group: {group}")
        data["group_name"] = group
    if not partial or "pattern" in data:
        pattern = str(data.get("pattern") or "").strip()
        if not pattern or len(pattern) > 255:
            raise ValueError("pattern must be 1..255 chars")
        if "麦放" in pattern:
            raise ValueError("「麦放」不是产品语义，不能写入路由词表")
        data["pattern"] = pattern
    if not partial or "match_type" in data:
        match_type = str(data.get("match_type") or "contains").strip()
        if match_type not in MATCH_TYPES:
            raise ValueError("match_type must be contains or regex")
        if match_type == "regex":
            re.compile(str(data.get("pattern") or ""))
        data["match_type"] = match_type
    if not partial or "gold_route" in data:
        route = str(data.get("gold_route") or "").strip()
        if route not in ROUTE_OPTIONS:
            raise ValueError(f"unsupported gold_route: {route}")
        data["gold_route"] = route
    if not partial or "source" in data:
        source = str(data.get("source") or "user_correct").strip()
        if not source:
            raise ValueError("source is required")
        data["source"] = source
    if "enabled" in data:
        data["enabled"] = 1 if data.get("enabled") else 0
    if "priority" in data and data["priority"] is not None:
        data["priority"] = int(data["priority"])
    return data


def create_route_keyword(payload: Mapping[str, Any]) -> dict[str, Any]:
    data = _validate_keyword_payload(payload)
    with get_conn() as conn:
        ensure_route_dicts_schema(conn)
        cur = conn.execute(
            "INSERT INTO route_keyword "
            "(group_name, pattern, match_type, destination, intent, reason, "
            "enabled, priority, source) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                data["group_name"],
                data["pattern"],
                data["match_type"],
                data["destination"],
                data["intent"],
                data["reason"],
                int(data.get("enabled", 1)),
                int(data.get("priority") or 0),
                "admin",
            ),
        )
        row_id = int(cur.lastrowid)
    invalidate_route_dict_cache()
    item = get_route_keyword(row_id)
    if item is None:
        raise RuntimeError("route_keyword missing after insert")
    return item


def create_route_trigger(payload: Mapping[str, Any]) -> dict[str, Any]:
    data = _validate_trigger_payload(payload)
    with get_conn() as conn:
        ensure_route_dicts_schema(conn)
        cur = conn.execute(
            "INSERT INTO route_trigger "
            "(group_name, pattern, match_type, gold_route, source, "
            "enabled, priority) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (
                data["group_name"],
                data["pattern"],
                data["match_type"],
                data["gold_route"],
                data["source"],
                int(data.get("enabled", 1)),
                int(data.get("priority") or 0),
            ),
        )
        row_id = int(cur.lastrowid)
    invalidate_route_dict_cache()
    item = get_route_trigger(row_id)
    if item is None:
        raise RuntimeError("route_trigger missing after insert")
    return item


def get_route_keyword(item_id: int) -> dict[str, Any] | None:
    with get_conn() as conn:
        if not table_columns(conn, "route_keyword"):
            return None
        row = conn.execute(
            "SELECT id, group_name, pattern, match_type, destination, intent, "
            "reason, enabled, priority, source, created_at, updated_at "
            "FROM route_keyword WHERE id = ?",
            (int(item_id),),
        ).fetchone()
    return _keyword_to_dict(row) if row is not None else None


def get_route_trigger(item_id: int) -> dict[str, Any] | None:
    with get_conn() as conn:
        if not table_columns(conn, "route_trigger"):
            return None
        row = conn.execute(
            "SELECT id, group_name, pattern, match_type, gold_route, source, "
            "enabled, priority, created_at, updated_at FROM route_trigger "
            "WHERE id = ?",
            (int(item_id),),
        ).fetchone()
    return _trigger_to_dict(row) if row is not None else None


def _apply_keyword_update(item_id: int, fields: Mapping[str, Any]) -> dict[str, Any] | None:
    current = get_route_keyword(item_id)
    if current is None:
        return None
    merged = {**current, **fields}
    data = _validate_keyword_payload(merged)
    with get_conn() as conn:
        conn.execute(
            "UPDATE route_keyword SET group_name = ?, pattern = ?, match_type = ?, "
            "destination = ?, intent = ?, reason = ?, enabled = ?, priority = ?, "
            "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (
                data["group_name"],
                data["pattern"],
                data["match_type"],
                data["destination"],
                data["intent"],
                data["reason"],
                int(data.get("enabled", 1)),
                int(data.get("priority") or 0),
                int(item_id),
            ),
        )
    invalidate_route_dict_cache()
    return get_route_keyword(item_id)


def _apply_trigger_update(item_id: int, fields: Mapping[str, Any]) -> dict[str, Any] | None:
    current = get_route_trigger(item_id)
    if current is None:
        return None
    merged = {**current, **fields}
    data = _validate_trigger_payload(merged)
    with get_conn() as conn:
        conn.execute(
            "UPDATE route_trigger SET group_name = ?, pattern = ?, match_type = ?, "
            "gold_route = ?, source = ?, enabled = ?, priority = ?, "
            "updated_at = CURRENT_TIMESTAMP WHERE id = ?",
            (
                data["group_name"],
                data["pattern"],
                data["match_type"],
                data["gold_route"],
                data["source"],
                int(data.get("enabled", 1)),
                int(data.get("priority") or 0),
                int(item_id),
            ),
        )
    invalidate_route_dict_cache()
    return get_route_trigger(item_id)


def update_route_keyword(item_id: int, payload: Mapping[str, Any]) -> dict[str, Any] | None:
    return _apply_keyword_update(item_id, payload)


def update_route_trigger(item_id: int, payload: Mapping[str, Any]) -> dict[str, Any] | None:
    return _apply_trigger_update(item_id, payload)


def set_route_keyword_enabled(item_id: int, enabled: bool) -> dict[str, Any] | None:
    return _apply_keyword_update(item_id, {"enabled": enabled})


def set_route_trigger_enabled(item_id: int, enabled: bool) -> dict[str, Any] | None:
    return _apply_trigger_update(item_id, {"enabled": enabled})


def delete_route_keyword(item_id: int) -> bool:
    with get_conn() as conn:
        if not table_columns(conn, "route_keyword"):
            return False
        cur = conn.execute("DELETE FROM route_keyword WHERE id = ?", (int(item_id),))
        deleted = int(cur.rowcount or 0) > 0
    if deleted:
        invalidate_route_dict_cache()
    return deleted


def delete_route_trigger(item_id: int) -> bool:
    with get_conn() as conn:
        if not table_columns(conn, "route_trigger"):
            return False
        cur = conn.execute("DELETE FROM route_trigger WHERE id = ?", (int(item_id),))
        deleted = int(cur.rowcount or 0) > 0
    if deleted:
        invalidate_route_dict_cache()
    return deleted


def patterns_snapshot(kind: str = "keyword") -> tuple[str, ...]:
    """测试用：已启用 pattern 的稳定快照，证明纠偏写入不会改词表。"""
    items = (
        list_route_keywords(enabled=True)["items"]
        if kind == "keyword"
        else list_route_triggers(enabled=True)["items"]
    )
    return tuple(f"{item['group_name']}|{item['pattern']}" for item in items)
