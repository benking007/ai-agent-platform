# -*- coding: utf-8 -*-
"""策略预设模板：持久化查询、管理员 CRUD 与默认 seed。"""

from __future__ import annotations

import copy
import json
import re
import sqlite3
from typing import Any, Optional

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field, StrictBool, field_validator

from .auth import get_current_user
from .db import get_conn
from .execution_profile import project_execution_profile
from .screen_spec import (
    compile_screen_spec,
    project_template_screen_fields,
    validate_screen_spec,
)

router = APIRouter(prefix="/api/templates", tags=["templates"])


def _validate_template_screen_conditions(value: dict[str, Any] | None) -> None:
    """Precompile condition-bearing templates without storing the projection.

    Historical templates may carry UI condition options without a universe or
    execution profile.  The synthetic A-share screening universe and default
    kind exist only for this validation pass; neither is written to card_config.
    """

    if not isinstance(value, dict):
        return
    project_template_screen_fields(value)
    conditions = value.get("conditions")
    if conditions in (None, [], {}):
        return
    projected = project_execution_profile(value, allow_flat=True).get(
        "execution_profile", {}
    )
    kind = str(projected.get("execution_kind") or "screen_only")
    if kind not in {
        "screen_only",
        "screen_then_analyze",
        "screen_then_aggregate",
    }:
        kind = "screen_only"
    universe = value.get("universe") or {
        "mode": "screening",
        "asset_type": "stock",
        "filters": {"market": "A"},
    }
    try:
        compiled = compile_screen_spec(
            universe,
            conditions,
            kind=kind,
            sort=value.get("sort"),
            limit=int(value.get("limit") or 100),
        )
        validate_screen_spec(compiled)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"conditions 无法编译为 ScreenSpecV1: {exc}") from exc


# 前端模板的默认变量只按各模板实际出现的尖括号变量写入数据库。
VAR_DEFAULTS = {
    "标的": "Apple",
    "目标事件": "目标事件",
    "投资理由": "投资理由",
    "触发条件": "触发条件",
    "频率": "一周",
    "目标产业": "目标产业",
    "执行时间": "执行时间",
    "时区": "北京时间",
    "组合阈值": "1.5%",
    "单只阈值": "2.0%",
}


# 与 apps/myfund-web/src/data/templates.js 对齐的持久化 seed 数据。
_FRONTEND_TEMPLATE_DATA = (
    {
        "key": "W1",
        "task_type": "W1_WATCH_TIME",
        "title": "W1 · 盯到某个时点",
        "desc": "盯住一只标的直到目标事件或时间点发生，到期给出解读，不做买卖建议。",
        "prompt": (
            "盯住 <标的>，一直盯到 <目标事件>。期间只在这三种情况下告诉我："
            "出现了会影响该事件结果的新信息、市场对该事件的预期发生了变化、"
            "或者出现了和我持有理由相关的变化。每次都说：变了什么、这对 <目标事件> "
            "意味着什么、哪些还没被确认。没有变化的日子不要推送，但每周给我一条运行回执。"
        ),
        "schedule": {"planType": "repeat", "freq": "daily", "time": "09:30"},
    },
    {
        "key": "W2",
        "task_type": "W2_WATCH_REASON",
        "title": "W2 · 按我的理由盯",
        "desc": "用一句话写下你的投资理由，myfund 按这条逻辑持续核对是否被打破。",
        "prompt": (
            "我持有 <标的>，理由是：<投资理由>。请盯住这条理由本身，不要盯股价。"
            "先拆出这条理由依赖的 3-5 个可验证前提，逐条说明用什么数据验证。"
        ),
        "schedule": {"planType": "repeat", "freq": "daily", "time": "09:30"},
    },
    {
        "key": "W3",
        "task_type": "W3_CONDITION",
        "category": "selfstock",
        "title": "W3 · 条件触发提醒",
        "desc": "价格跌破 EMA21、RSI 低于 30、量超 20 日均量 2 倍等条件触发解读。",
        "prompt": (
            "盯住 <标的>，满足 <触发条件> 时提醒我。（条件示例：跌破 EMA21、RSI 低于 30、"
            "成交量超 20 日均量 2 倍、BTC funding rate 转负。）触发时不要只告诉我触发了，"
            "同时告诉我：这个条件在过去 N 次触发之后分别发生了什么、这一次的背景和历史相比"
            "有什么不同、以及这个信号在什么情况下大概率是假信号。"
        ),
        "schedule": {"planType": "repeat", "freq": "30m", "time": "08:30"},
        "card_config": {
            "icon": "bell",
            "freq": "30m",
            "time": "08:30",
            "plan_type": "repeat",
            "enabled": True,
            "conditions": [
                {"key": "ema21", "label": "跌破 EMA21"},
                {"key": "rsi30", "label": "RSI 低于 30"},
                {"key": "vol2x", "label": "量超 20 日均量 2 倍"},
                {"key": "custom", "label": "自定义"},
            ],
            "order": 2,
        },
    },
    {
        "key": "W3-CHG",
        "task_type": "W3_CONDITION",
        "category": "selfstock",
        "title": "W3 · 涨跌提醒",
        "desc": "自选股单日涨跌幅达到阈值时触发解读（如单日涨幅超 5%）。",
        "prompt": (
            "盯住 <标的>，满足 <触发条件> 时提醒我。（条件示例：单日涨跌幅超过 5%、"
            "跌破 EMA21、RSI 低于 30。）触发时不要只告诉我触发了，同时告诉我："
            "这个条件在过去 N 次触发之后分别发生了什么、这一次的背景和历史相比有什么不同、"
            "以及这个信号在什么情况下大概率是假信号。"
        ),
        "schedule": {"planType": "repeat", "freq": "30m", "time": "08:30"},
        "card_config": {
            "icon": "trend",
            "freq": "30m",
            "time": "08:30",
            "plan_type": "repeat",
            "enabled": True,
            "conditions": [
                {"key": "ema21", "label": "跌破 EMA21"},
                {"key": "rsi30", "label": "RSI 低于 30"},
                {"key": "vol2x", "label": "量超 20 日均量 2 倍"},
                {"key": "custom", "label": "自定义"},
            ],
            "order": 3,
        },
    },
    {
        "key": "W4",
        "task_type": "W4_PORTFOLIO_REVIEW",
        "title": "W4 · 组合定期体检",
        "desc": "定期检查自选组合的集中度、相关性和风格漂移，输出体检摘要。",
        "prompt": (
            "每 <频率> 帮我复盘一次持仓风险：集中度有没有变化、持仓两两之间的相关性有没有升高、"
            "有没有出现新的隐性重复暴露、以及哪些持仓需要调整。"
        ),
        "schedule": {"planType": "repeat", "freq": "weekly", "time": "18:00"},
    },
    {
        "key": "W5",
        "task_type": "W5_INDUSTRY_CHAIN",
        "title": "W5 · 产业链盯梢",
        "desc": "沿上下游跟踪瓶颈、价格传导和关键新闻，提示链条上的变化。",
        "prompt": (
            "盯住 <目标产业> 这条产业链，重点盯瓶颈环节——供给最紧、交期最长、最难替代的那一段。"
            "出现以下任何一种情况时提醒我：瓶颈环节出现任何变化。"
        ),
        "schedule": {"planType": "repeat", "freq": "daily", "time": "09:30"},
    },
    {
        "key": "W6",
        "task_type": "W6_SCHEDULED_REPORT",
        "category": "selfstock",
        "title": "W6 · 我的定时研报",
        "desc": "按模板在指定时间生成自选股解读，例如每天北京时间 08:30。",
        "prompt": (
            "按我下面给的模板，在 <执行时间>（我的时区是 <时区>）自动生成并推送给我。"
            "报告内容模板：每次输出都在开头标注数据截止时间与来源。"
        ),
        "schedule": {"planType": "repeat", "freq": "daily", "time": "08:30"},
        "card_config": {
            "icon": "cal",
            "freq": "daily",
            "time": "08:30",
            "plan_type": "repeat",
            "enabled": True,
            "conditions": [],
            "order": 1,
        },
    },
    {
        "key": "F1-EPS",
        "task_type": "F1_EPS",
        "category": "fundamental",
        "title": "F1 · 一致性预期与预期差",
        "desc": "跟踪机构一致预期 EPS（未来 1-3 年）与预期差，判断盈利预期方向。",
        "prompt": (
            "按我下面给的模板，跟踪 <标的> 的机构一致预期 EPS 与预期差："
            "未来 1-3 年一致预期 EPS 均值与预测机构数、与上次相比的上调/下调及幅度、"
            "实际业绩与一致预期的差距（预期差）、结合行业平均判断预期水平。"
            "每次输出标注数据日期与来源。只说明发生了什么、为何重要、今天观察什么，不做买卖建议。"
        ),
        "schedule": {"planType": "repeat", "freq": "daily", "time": "09:00"},
    },
    {
        "key": "F1",
        "task_type": "F1_FUND_PREVIEW",
        "category": "fund",
        "title": "F1 · 基金盘前解读",
        "desc": "每天 08:40 穿透自选基金，输出暴露地图与盘前驱动。",
        "prompt": (
            "每天北京时间 08:40，按我的自选基金生成盘前穿透早报："
            "组合暴露地图、隔夜/盘前驱动、今日观察点。"
            "只说明发生了什么、为何重要、今天观察什么，不做买卖建议。"
            "标注昨日披露净值 + 今日预估。"
        ),
        "schedule": {"planType": "repeat", "freq": "daily", "time": "08:40"},
        "card_config": {
            "icon": "chart",
            "freq": "daily",
            "time": "08:40",
            "plan_type": "repeat",
            "enabled": True,
            "conditions": [],
            "order": 10,
        },
    },
    {
        "key": "F2",
        "task_type": "F2_EST_ALERT",
        "category": "fund",
        "title": "F2 · 估算预警",
        "desc": "盘中 30 分钟检查组合/单只估算阈值，防抖后播报。",
        "prompt": (
            "盘中每 30 分钟按净值估算检查我的自选基金。"
            "组合绝对值达到 <组合阈值> 或单只达到 <单只阈值> 时播报。"
            "关键数字前置，结尾保留免责声明，不做买卖建议。"
        ),
        "schedule": {"planType": "repeat", "freq": "30m", "time": "09:30"},
        "card_config": {
            "icon": "bell",
            "freq": "30m",
            "time": "09:30",
            "plan_type": "repeat",
            "enabled": True,
            "conditions": [],
            "order": 11,
        },
    },
    {
        "key": "F3",
        "task_type": "F3_LOOKTHROUGH",
        "category": "fund",
        "title": "F3 · 穿仓分析",
        "desc": "低频穿透体检：集中度、重叠、风格漂移与可追溯风险清单。",
        "prompt": (
            "对我的自选基金做穿仓分析：集中度、个股重叠、行业暴露、风格漂移。"
            "风险清单必须可追溯到基金/标的/数值；无法判定的漂移写「无法判定」。"
        ),
        "schedule": {"planType": "once", "freq": "manual", "time": "09:00"},
        "card_config": {
            "icon": "shield",
            "freq": "manual",
            "time": "09:00",
            "plan_type": "once",
            "enabled": True,
            "conditions": [],
            "order": 12,
        },
    },
)

_BREAKOUT_20D_SCREEN_DECLARATION = {
    "universe": {"mode": "screening"},
    "conditions": [
        {
            "field_id": "close_vs_high",
            "op": "gte",
            "window": "20d",
            "unit": "ratio",
            "value": 1.0,
            "missing": "drop",
        },
        {
            "field_id": "volume_ratio",
            "op": "gt",
            "window": "5d",
            "unit": "ratio",
            "value": 1.5,
            "missing": "drop",
        },
        {
            "field_id": "amplitude_5d",
            "op": "lte",
            "window": "5d",
            "unit": "percent",
            "value": 10,
            "missing": "drop",
        },
    ],
    "sort": {"field_id": "volume_ratio", "direction": "desc"},
    "labels": ["次日开盘关注"],
}

_MULTI_MA_BULLISH_SCREEN_DECLARATION = {
    "universe": {"mode": "screening"},
    "conditions": [
        {
            "field_id": "is_multi_ma_bullish",
            "op": "eq",
            "window": "60d",
            "unit": "boolean",
            "value": True,
            "missing": "drop",
        },
        {
            "field_id": "ma_slope",
            "op": "gt",
            "window": "60d",
            "unit": "percent",
            "value": 0,
            "missing": "drop",
        },
        {
            "field_id": "ma5_vs_ma60",
            "op": "gt",
            "window": "60d",
            "unit": "percent",
            "value": 0,
            "missing": "drop",
        },
    ],
    "sort": {"field_id": "ma5_vs_ma60", "direction": "asc"},
}

_GROWTH_ACCELERATOR_SCREEN_DECLARATION = {
    "universe": {"mode": "screening"},
    "conditions": [
        {
            "field_id": "profit_growth_acceleration",
            "op": "gt",
            "window": "latest_quarter",
            "unit": "percentage_point",
            "value": 0,
            "missing": "drop",
        },
        {
            "field_id": "revenue_growth_acceleration",
            "op": "gt",
            "window": "latest_quarter",
            "unit": "percentage_point",
            "value": 0,
            "missing": "drop",
        },
        {
            "field_id": "netprofit_growth_yoy",
            "op": "gt",
            "window": "latest_quarter",
            "unit": "percent",
            "value": 15,
            "missing": "drop",
        },
    ],
    "sort": {"field_id": "profit_growth_acceleration", "direction": "desc"},
}

_BUILTIN_CARD_CONFIG_BACKFILLS = {
    "breakout_20d": _BREAKOUT_20D_SCREEN_DECLARATION,
    "multi_ma_bullish": _MULTI_MA_BULLISH_SCREEN_DECLARATION,
    "growth_accelerator": _GROWTH_ACCELERATOR_SCREEN_DECLARATION,
}


def get_builtin_screen_declaration(template_id: str) -> dict[str, Any] | None:
    """Return an isolated copy of a built-in deterministic screen declaration."""

    declaration = _BUILTIN_CARD_CONFIG_BACKFILLS.get(str(template_id or "").strip())
    return copy.deepcopy(declaration) if declaration is not None else None

_TEMPLATE_COLS = (
    'id, "key", task_type, category, title, "desc", prompt, '
    "var_defaults, schedule, enabled, sort_order, card_config"
)

_VAR_RE = re.compile(r"<([^>]+)>")


def _parse_json_object(raw: Any) -> dict:
    if isinstance(raw, dict):
        return raw
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return value if isinstance(value, dict) else {}


def _var_defaults_for_prompt(prompt: str) -> dict:
    names = []
    for match in _VAR_RE.finditer(prompt or ""):
        name = match.group(1).strip()
        if name in VAR_DEFAULTS and name not in names:
            names.append(name)
    return {name: VAR_DEFAULTS[name] for name in names}


def _frontend_template(task_type: str) -> Optional[dict]:
    for item in _FRONTEND_TEMPLATE_DATA:
        if item["task_type"] == task_type or item["key"] == task_type:
            return item
    return None


def is_frontend_default_prompt(task_type: str, prompt: str) -> bool:
    """判断 prompt 是否仍是内置前端模板，用于自动化旧四段式执行兼容。"""
    item = _frontend_template(task_type)
    return bool(item and prompt == item["prompt"])


def _row_card_config(row: sqlite3.Row) -> dict:
    keys = row.keys()
    if "card_config" not in keys:
        frontend = _frontend_template(str(row["task_type"] or ""))
        return dict((frontend or {}).get("card_config") or {})
    return _parse_json_object(row["card_config"])


def _row_to_api(row: sqlite3.Row) -> dict:
    return {
        "id": int(row["id"]),
        "key": row["key"],
        "task_type": row["task_type"],
        "category": row["category"],
        "title": row["title"],
        "desc": row["desc"],
        "prompt": row["prompt"],
        "var_defaults": _parse_json_object(row["var_defaults"]),
        "schedule": _parse_json_object(row["schedule"]),
        "enabled": bool(row["enabled"]),
        "sort_order": int(row["sort_order"] or 0),
        "card_config": _row_card_config(row),
    }


def _fallback_templates(category: Optional[str] = None) -> list[dict]:
    """task_template 尚未建立时回退硬编码 + 旧 automation.TASK_TEMPLATES。"""
    from .automation import TASK_TEMPLATES

    legacy_by_type = {item.get("task_type"): item for item in TASK_TEMPLATES}
    result = []
    for index, frontend in enumerate(_FRONTEND_TEMPLATE_DATA):
        cat = str(frontend.get("category") or "watch")
        if category and cat != category:
            continue
        task_type = str(frontend.get("task_type") or "")
        legacy = legacy_by_type.get(task_type) or {}
        prompt = str(frontend.get("prompt") or legacy.get("prompt") or "")
        result.append(
            {
                "id": index + 1,
                "key": str(frontend.get("key") or task_type),
                "task_type": task_type,
                "category": cat,
                "title": str(frontend.get("title") or legacy.get("name") or ""),
                "desc": str(frontend.get("desc") or legacy.get("description") or ""),
                "prompt": prompt,
                "var_defaults": _var_defaults_for_prompt(prompt),
                "schedule": dict(frontend.get("schedule") or {}),
                "enabled": True,
                "sort_order": index,
                "card_config": dict(frontend.get("card_config") or {}),
            }
        )
    return result


def list_templates(category: Optional[str] = None) -> dict:
    """按排序返回持久化模板；空库回退硬编码模板。"""
    category = category.strip() if isinstance(category, str) else category
    try:
        with get_conn() as conn:
            total = conn.execute("SELECT COUNT(*) FROM task_template").fetchone()[0]
            sql = (
                f"SELECT {_TEMPLATE_COLS} FROM task_template"
            )
            args: list[Any] = []
            if category:
                sql += " WHERE category = ?"
                args.append(category)
            sql += ' ORDER BY sort_order ASC, "key" ASC'
            rows = conn.execute(sql, args).fetchall()
    except sqlite3.OperationalError:
        return {"items": _fallback_templates(category)}
    if not total:
        return {"items": _fallback_templates(category)}
    return {"items": [_row_to_api(row) for row in rows]}


def legacy_templates(items: list[dict]) -> list[dict]:
    """将持久化模板投影为旧 /api/automations/templates 的字段形状。"""
    from .automation import TASK_TEMPLATES

    legacy_by_type = {item.get("task_type"): item for item in TASK_TEMPLATES}
    result = []
    for item in items:
        task_type = str(item.get("task_type") or "")
        legacy = dict(legacy_by_type.get(task_type) or {})
        if not legacy:
            legacy = {
                "task_type": task_type,
                "name": item.get("title") or "",
                "description": item.get("desc") or "",
                "prompt": item.get("prompt") or "",
            }
        else:
            legacy["name"] = item.get("title") or legacy.get("name") or ""
            legacy["description"] = item.get("desc") or legacy.get("description") or ""
            if not is_frontend_default_prompt(task_type, item.get("prompt") or ""):
                legacy["prompt"] = item.get("prompt") or legacy.get("prompt") or ""
        result.append(legacy)
    return result


def get_template_definition(template_id: Optional[str]) -> Optional[dict]:
    """按 key / 数字 id 精确取模板；task_type 仅作存量兼容回退。"""
    key = str(template_id or "").strip()
    if not key:
        return None
    items = list_templates().get("items") or []
    exact = next(
        (
            item
            for item in items
            if str(item.get("key") or "") == key
            or str(item.get("id") or "") == key
        ),
        None,
    )
    if exact is not None:
        return dict(exact)
    compatible = next(
        (item for item in items if str(item.get("task_type") or "") == key), None
    )
    return dict(compatible) if compatible is not None else None


def get_template_prompt(template_id: Optional[str]) -> Optional[str]:
    """按模板身份取 prompt；同 task_type 多模板不会再互相退化。"""
    template = get_template_definition(template_id)
    if template is not None:
        prompt = str(template.get("prompt") or "").strip()
        if prompt:
            return prompt

    key = str(template_id or "").strip()
    if not key:
        return None
    from .automation import AGENT_PROMPTS

    prompt = str(AGENT_PROMPTS.get(key) or "").strip()
    return prompt or None


def ensure_card_config_column(conn: sqlite3.Connection) -> None:
    """幂等：老库 task_template 补 card_config JSON 列。"""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(task_template)").fetchall()}
    if cols and "card_config" not in cols:
        conn.execute(
            "ALTER TABLE task_template ADD COLUMN card_config TEXT NOT NULL DEFAULT '{}'"
        )


def _backfill_builtin_card_configs(conn: sqlite3.Connection) -> None:
    """Add missing built-in declarations without overwriting operator edits."""

    for template_key, additions in _BUILTIN_CARD_CONFIG_BACKFILLS.items():
        row = conn.execute(
            'SELECT id, card_config FROM task_template WHERE "key" = ?',
            (template_key,),
        ).fetchone()
        if row is None:
            continue
        card_config = _parse_json_object(row["card_config"])
        changed = False
        for key, value in additions.items():
            if key not in card_config:
                card_config[key] = value
                changed = True
        if not changed:
            continue
        project_execution_profile(card_config, allow_flat=True)
        _validate_template_screen_conditions(card_config)
        conn.execute(
            "UPDATE task_template SET card_config = ? WHERE id = ?",
            (json.dumps(card_config, ensure_ascii=False), int(row["id"])),
        )


def _seed_templates(conn: sqlite3.Connection) -> None:
    from .automation import TASK_TEMPLATES
    from .db import is_mysql

    if not is_mysql():
        ensure_card_config_column(conn)
    existing = int(conn.execute("SELECT COUNT(*) AS n FROM task_template").fetchone()["n"])
    if existing >= len(_FRONTEND_TEMPLATE_DATA):
        _backfill_builtin_card_configs(conn)
        return
    legacy_by_type = {item.get("task_type"): item for item in TASK_TEMPLATES}
    rows = []
    updates = []
    for sort_order, frontend in enumerate(_FRONTEND_TEMPLATE_DATA):
        legacy = legacy_by_type.get(frontend["task_type"], {})
        task_type = str(legacy.get("task_type") or frontend["task_type"])
        prompt = str(frontend["prompt"] or legacy.get("prompt") or "")
        category = str(frontend.get("category") or "watch")
        card_config = dict(frontend.get("card_config") or {})
        cfg_json = json.dumps(card_config, ensure_ascii=False)
        rows.append(
            (
                frontend["key"],
                task_type,
                category,
                frontend["title"],
                frontend["desc"],
                prompt,
                json.dumps(_var_defaults_for_prompt(prompt), ensure_ascii=False),
                json.dumps(frontend["schedule"], ensure_ascii=False),
                sort_order,
                cfg_json,
            )
        )
        if card_config:
            updates.append((cfg_json, frontend["key"]))
    conn.executemany(
        "INSERT OR IGNORE INTO task_template "
        '("key", task_type, category, title, "desc", prompt, var_defaults, '
        "schedule, enabled, sort_order, created_by, card_config) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?, NULL, ?)",
        rows,
    )
    # 空表刚插入已带 card_config，不必再逐条 UPDATE
    if existing:
        for cfg_json, key in updates:
            conn.execute(
                "UPDATE task_template SET card_config = ? "
                'WHERE "key" = ? AND (card_config IS NULL OR card_config = \'\' '
                "OR card_config = '{}')",
                (cfg_json, key),
            )
    _backfill_builtin_card_configs(conn)


def seed_default_templates(conn: Optional[sqlite3.Connection] = None) -> None:
    """首次建表写入 W1–W6 + F1–F3；key 已存在时跳过，重复启动保持幂等。"""
    if conn is not None:
        _seed_templates(conn)
        return
    with get_conn() as own_conn:
        _seed_templates(own_conn)


# 便于迁移/测试调用的短别名。
seed_templates = seed_default_templates


class TemplateCreate(BaseModel):
    key: str = Field(min_length=1, max_length=64)
    task_type: str = Field(min_length=1, max_length=64)
    category: str = Field(default="watch", min_length=1, max_length=64)
    title: str = Field(min_length=1, max_length=200)
    desc: str = Field(default="", max_length=2000)
    prompt: str = Field(min_length=1, max_length=20000)
    var_defaults: dict[str, Any] = Field(default_factory=dict)
    schedule: dict[str, Any] = Field(default_factory=dict)
    card_config: Optional[dict[str, Any]] = None
    enabled: StrictBool = True
    sort_order: int = 0

    @field_validator("card_config")
    @classmethod
    def validate_card_config(cls, value: Optional[dict[str, Any]]):
        if value is not None:
            project_execution_profile(value, allow_flat=True)
            _validate_template_screen_conditions(value)
        return value


class TemplateUpdate(BaseModel):
    key: Optional[str] = Field(default=None, min_length=1, max_length=64)
    task_type: Optional[str] = Field(default=None, min_length=1, max_length=64)
    category: Optional[str] = Field(default=None, min_length=1, max_length=64)
    title: Optional[str] = Field(default=None, min_length=1, max_length=200)
    desc: Optional[str] = Field(default=None, max_length=2000)
    prompt: Optional[str] = Field(default=None, min_length=1, max_length=20000)
    var_defaults: Optional[dict[str, Any]] = None
    schedule: Optional[dict[str, Any]] = None
    card_config: Optional[dict[str, Any]] = None
    enabled: Optional[StrictBool] = None
    sort_order: Optional[int] = None

    @field_validator("card_config")
    @classmethod
    def validate_card_config(cls, value: Optional[dict[str, Any]]):
        if value is not None:
            project_execution_profile(value, allow_flat=True)
            _validate_template_screen_conditions(value)
        return value


def get_admin_user(user: dict = Depends(get_current_user)) -> dict:
    """管理员依赖：登录用户之外再校验 user.role。"""
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="需要管理员权限")
    return user


def _required_text(values: dict, name: str) -> str:
    value = str(values.get(name) or "").strip()
    if not value:
        raise HTTPException(status_code=422, detail=f"{name} 不能为空")
    return value


def _create_values(body: TemplateCreate) -> dict:
    values = body.model_dump()
    for name in ("key", "task_type", "category", "title", "prompt"):
        values[name] = _required_text(values, name)
    values["desc"] = str(values.get("desc") or "").strip()
    return values


def _template_by_id(
    conn: sqlite3.Connection, template_id: int
) -> Optional[sqlite3.Row]:
    return conn.execute(
        f"SELECT {_TEMPLATE_COLS} FROM task_template WHERE id = ?",
        (template_id,),
    ).fetchone()


@router.get("")
def list_templates_api(
    category: Optional[str] = Query(default=None, max_length=64),
    _user: dict = Depends(get_current_user),
):
    return list_templates(category)


@router.post("", status_code=201)
def create_template(body: TemplateCreate, user: dict = Depends(get_admin_user)):
    values = _create_values(body)
    try:
        with get_conn() as conn:
            cur = conn.execute(
                "INSERT INTO task_template "
                '("key", task_type, category, title, "desc", prompt, var_defaults, '
                "schedule, enabled, sort_order, created_by, card_config) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    values["key"],
                    values["task_type"],
                    values["category"],
                    values["title"],
                    values["desc"],
                    values["prompt"],
                    json.dumps(values["var_defaults"], ensure_ascii=False),
                    json.dumps(values["schedule"], ensure_ascii=False),
                    int(values["enabled"]),
                    values["sort_order"],
                    user["id"],
                    json.dumps(values.get("card_config") or {}, ensure_ascii=False),
                ),
            )
            row = _template_by_id(conn, int(cur.lastrowid))
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=409, detail="模板 key 已存在")
    return _row_to_api(row)


@router.put("/{template_id}")
def update_template(
    template_id: int,
    body: TemplateUpdate,
    _user: dict = Depends(get_admin_user),
):
    updates = body.model_dump(exclude_unset=True)
    if not updates:
        with get_conn() as conn:
            row = _template_by_id(conn, template_id)
        if row is None:
            raise HTTPException(status_code=404, detail="模板不存在")
        return _row_to_api(row)

    text_fields = {"key", "task_type", "category", "title", "desc", "prompt"}
    for name in text_fields & updates.keys():
        if updates[name] is None:
            raise HTTPException(status_code=422, detail=f"{name} 不能为 null")
        updates[name] = str(updates[name]).strip()
        if name != "desc" and not updates[name]:
            raise HTTPException(status_code=422, detail=f"{name} 不能为空")

    assignments = []
    args: list[Any] = []
    for name, value in updates.items():
        if value is None:
            raise HTTPException(status_code=422, detail=f"{name} 不能为 null")
        column = '"desc"' if name == "desc" else name
        if name in {"var_defaults", "schedule", "card_config"}:
            value = json.dumps(value, ensure_ascii=False)
        elif name == "enabled":
            value = int(value)
        assignments.append(f"{column} = ?")
        args.append(value)
    assignments.append("updated_at = datetime('now')")
    args.append(template_id)

    try:
        with get_conn() as conn:
            current = _template_by_id(conn, template_id)
            if current is None:
                raise HTTPException(status_code=404, detail="模板不存在")
            conn.execute(
                f"UPDATE task_template SET {', '.join(assignments)} WHERE id = ?", args
            )
            row = _template_by_id(conn, template_id)
    except sqlite3.IntegrityError:
        raise HTTPException(status_code=409, detail="模板 key 已存在")
    return _row_to_api(row)


@router.delete("/{template_id}", status_code=204)
def delete_template(template_id: int, _user: dict = Depends(get_admin_user)):
    with get_conn() as conn:
        current = _template_by_id(conn, template_id)
        if current is None:
            raise HTTPException(status_code=404, detail="模板不存在")
        conn.execute("DELETE FROM task_template WHERE id = ?", (template_id,))
