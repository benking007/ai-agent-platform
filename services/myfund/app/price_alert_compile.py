# -*- coding: utf-8 -*-
"""一句到价提醒 → 产品 / 指标 / 触发展示图。

映射（展示图，禁止手写运行图）：

- 标的 → ``product.data.symbol``。伦敦金 / XAUUSD；伦敦银 / XAGUSD；
  股票代码交给 ``normalize_security``。茅台固定为 ``600519.SH``。
- 条件 → ``indicator``。伦敦金现价字段 ``xau_usd``（``metals_snapshot``）；
  股票现价字段 ``last``（``tech_snapshot``）。低于 A 且高于 B 在规格里仍是
  ``op=not_between``，``value`` 为下界、``value2`` 为上界。
- 频率 → ``trigger``。``intervalSec`` 默认 300（至少 60），``cooldownSec``
  默认 1800，``dailyLimit`` 默认 0。贵金属 ``offHours=true``（全天）；
  股票 ``offHours=false``（只在交易时段）。
- 纯提醒 ``action=notify_only``（命中不调 LLM）。用户要写几句原因时才用
  ``trigger_run`` 极短 Harness。双向纯提醒拆成 lt / gt 两条链，汇入同一
  提示词：``lower_graph`` 已允许多链，命中文案用现成的「小于 / 大于」写清方向。
  要短文时仍是一条 ``not_between``。
- ``lower_graph`` 把产品收成 ``data_script``、触发收成 ``watch``，
  ``action`` 从触发节点带过去；省略时仍是 ``trigger_run``。指标吸收进 watch。
  保存的 definition 仍是展示图。
- 调度用 ``plan_type=manual`` + ``schedule_type=none``，避免带 ``bot_id``
  的任务被调度器当成 W6 唤醒。命中只走 watch 轮询。

编不了的多标的、或明确的「每 N 分钟写分析」，降级为 ``create_bot_schedule``
并在回复里写明原因。缺标的、缺阈值、外部渠道未配置时不建任务。

同一用户、同一 bot、同一标的和同一阈值已有未结束的到价工作流时，再次创建
沿用那一条，不再插入。双向 ``not_between`` 与拆开的低于 / 高于视为同一条。
"""

from __future__ import annotations

import json
import logging
import math
import re
from dataclasses import dataclass
from typing import Any

logger = logging.getLogger(__name__)

from fastapi import HTTPException

_SOURCE = "mybot_workflow"
_DEFAULT_INTERVAL_SEC = 300
# 已结束的不挡新任务。暂停的仍算同一条，避免关掉一条后又被对话重新堆上去。
_OPEN_PRICE_ALERT_STATUSES = frozenset(
    {"draft", "pending_approval", "active", "paused", "building"}
)
_DEFAULT_COOLDOWN_SEC = 1800
_RANGE_OPS = frozenset({"between", "not_between"})
_OPS = frozenset({"gt", "gte", "lt", "lte", "eq", "ne", "between", "not_between"})
_METAL_SYMBOLS = frozenset({"XAUUSD", "XAGUSD"})
_NUM = r"(?:\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)"
_CMP_RE = re.compile(
    rf"(不低于|不超过|不高于|不少于|低于|少于|跌破|跌穿|跌到|不到|高于|涨过|涨破|涨到|突破|站上)\s*({_NUM})"
)
_SIDE_RE = re.compile(rf"({_NUM})\s*(以下|以上|之下|之上)")
_BETWEEN_RE = re.compile(rf"(不在|在)\s*({_NUM})\s*(?:到|至|~|～|—|－|-)\s*({_NUM})")
_CMP_OP = {
    "不低于": "gte",
    "不少于": "gte",
    "不超过": "lte",
    "不高于": "lte",
    "低于": "lt",
    "少于": "lt",
    "跌破": "lt",
    "跌穿": "lt",
    "跌到": "lt",
    "不到": "lt",
    "高于": "gt",
    "涨过": "gt",
    "涨破": "gt",
    "涨到": "gt",
    "突破": "gt",
    "站上": "gt",
}
_SIDE_OP = {"以下": "lt", "之下": "lt", "以上": "gt", "之上": "gt"}
_ALIASES: tuple[tuple[str, str, str, str, str], ...] = (
    ("伦敦黄金", "XAUUSD", "xau_usd", "伦敦金", "美元/盎司"),
    ("现货黄金", "XAUUSD", "xau_usd", "伦敦金", "美元/盎司"),
    ("国际黄金", "XAUUSD", "xau_usd", "伦敦金", "美元/盎司"),
    ("伦敦金", "XAUUSD", "xau_usd", "伦敦金", "美元/盎司"),
    ("国际金", "XAUUSD", "xau_usd", "伦敦金", "美元/盎司"),
    ("伦敦白银", "XAGUSD", "xag_usd", "伦敦银", "美元/盎司"),
    ("现货白银", "XAGUSD", "xag_usd", "伦敦银", "美元/盎司"),
    ("伦敦银", "XAGUSD", "xag_usd", "伦敦银", "美元/盎司"),
    ("国际银", "XAGUSD", "xag_usd", "伦敦银", "美元/盎司"),
    ("贵州茅台", "600519.SH", "last", "贵州茅台", "元"),
    ("茅台", "600519.SH", "last", "贵州茅台", "元"),
)
_TICKER_RE = re.compile(r"(?<![A-Za-z])(XAUUSD|XAGUSD)(?![A-Za-z])", re.IGNORECASE)
_ASHARE_RE = re.compile(
    r"(?<![A-Za-z0-9])(\d{6})(?:\.(SH|SZ|BJ))?(?!\d)", re.IGNORECASE
)
_CHANNEL_WORDS = (
    ("飞书", "feishu"),
    ("钉钉", "dingtalk"),
    ("微信", "wechat"),
    ("邮件", "email"),
    ("邮箱", "email"),
    ("telegram", "telegram"),
    ("电报", "telegram"),
)
_CHANNEL_ALIASES = {
    "mybot": "mybot",
    "bot": "mybot",
    "当前bot": "mybot",
    "这个bot": "mybot",
    "wechat": "wechat",
    "微信": "wechat",
    "feishu": "feishu",
    "飞书": "feishu",
    "dingtalk": "dingtalk",
    "钉钉": "dingtalk",
    "email": "email",
    "邮件": "email",
    "邮箱": "email",
    "qq": "qq",
    "telegram": "telegram",
    "电报": "telegram",
}
_OP_WORD = {
    "lt": "低于",
    "lte": "不高于",
    "gt": "高于",
    "gte": "不低于",
    "eq": "等于",
    "ne": "不等于",
}
_ANALYSIS_CUES = ("走势", "研报", "深度分析", "写一篇分析")
_WATCH_CUES = ("盯", "到价", "跌破", "涨过", "涨破", "突破", "提醒")
_HARNESS_CUES = (
    "写一",
    "写两",
    "写几",
    "写段",
    "研报",
    "走势",
    "深度分析",
    "说明原因",
    "解释一下",
    "分析一下",
    "分析原因",
)


@dataclass(frozen=True)
class PriceAlertSpec:
    symbol: str
    field: str
    op: str
    value: int | float
    value2: int | float | None
    interval_sec: int
    daily_limit: int
    off_hours: bool
    cooldown_sec: int
    channel: str
    label: str
    unit: str
    name: str
    prompt: str
    description: str
    action: str


@dataclass(frozen=True)
class PriceAlertDecision:
    kind: str
    message: str = ""
    spec: PriceAlertSpec | None = None


def interpret_price_alert(
    text: str,
    *,
    symbol: str | None = None,
    field: str | None = None,
    op: str | None = None,
    value: int | float | None = None,
    value2: int | float | None = None,
    interval_sec: int | None = None,
    cooldown_sec: int | None = None,
    daily_limit: int | None = None,
    channel: str | None = None,
    name: str | None = None,
) -> PriceAlertDecision:
    """把原话收成一条到价规格。不落库。"""
    raw = _clean(text)
    explicit = _explicit_ready(symbol, op, value, value2)
    if not raw and not explicit:
        return PriceAlertDecision("clarify", "请说要盯的标的和价格。")
    if raw and not explicit and not _price_attempt(raw):
        if _wants_periodic_essay(raw):
            return PriceAlertDecision("degrade", "这是定时写分析，不是单条件到价")
        if _analysis_without_threshold(raw):
            return PriceAlertDecision(
                "clarify",
                "这是走势分析，不是到价提醒。要分析请说「请专家」；"
                "要盯价格请给出跌破或涨过的数字。任务没有创建。",
            )
        return PriceAlertDecision("ignore", "没有到价条件。")
    try:
        found = _symbols(raw) if raw else []
    except HTTPException as exc:
        return PriceAlertDecision("clarify", str(exc.detail))
    if len({item[0] for item in found}) > 1 and not symbol:
        return PriceAlertDecision("degrade", "多个标的还不能编成一条到价工作流")
    if not found and not symbol:
        return PriceAlertDecision(
            "clarify",
            "要盯哪个标的？例如伦敦金，或 600519。任务没有创建。",
        )
    chosen = _pick_symbol(found, symbol)
    if isinstance(chosen, PriceAlertDecision):
        return chosen
    comparisons = _comparisons(raw) if raw else []
    built = _condition(comparisons, op=op, value=value, value2=value2)
    if isinstance(built, PriceAlertDecision):
        return built
    resolved_op, resolved_value, resolved_value2 = built
    cadence = _cadence(raw, interval_sec, cooldown_sec, daily_limit)
    if isinstance(cadence, PriceAlertDecision):
        return cadence
    resolved_channel = _channel(raw, channel)
    if isinstance(resolved_channel, PriceAlertDecision):
        return resolved_channel
    spec = _spec_from_parts(
        raw,
        symbol_info=chosen,
        field_name=field,
        op=resolved_op,
        value=resolved_value,
        value2=resolved_value2,
        interval_sec=cadence[0],
        cooldown_sec=cadence[1],
        daily_limit=cadence[2],
        channel=resolved_channel,
        name=name,
    )
    if isinstance(spec, PriceAlertDecision):
        return spec
    return PriceAlertDecision("ready", spec=spec)


def compile_price_alert_definition(spec: PriceAlertSpec) -> dict[str, Any]:
    """展示图 definition。调用 ``compile_workflow`` / ``lower_graph`` 校验，不改 lowering。"""
    from .workflow.contract import NOTIFY_CHANNELS
    from .workflow.plan import compile_workflow

    if spec.channel not in NOTIFY_CHANNELS:
        raise HTTPException(status_code=400, detail=f"不支持的通知渠道: {spec.channel}")
    graph = _display_graph(spec)
    definition: dict[str, Any] = {
        "schema_version": 1,
        "source": _SOURCE,
        "plan_type": "manual",
        "lifecycle_schema_version": 1,
        "completion_policy": "any_terminal",
        "params": {"workflow": graph},
        "output_contract": {"format": "markdown"},
    }
    try:
        compile_workflow(definition)
    except (TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=400,
            detail=f"没法编成工作流：{exc}。任务没有创建。",
        ) from exc
    return definition


def _norm_symbol(symbol: str) -> str:
    text = str(symbol or "").strip()
    if re.fullmatch(r"[A-Za-z0-9.]+", text):
        return text.upper()
    return text


def _norm_bound(value: Any) -> str | None:
    if value is None or value == "":
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    if number.is_integer():
        return str(int(number))
    return f"{number:.8f}".rstrip("0").rstrip(".")


def _price_identity(
    symbol: str,
    field: str,
    op: str,
    value: Any,
    value2: Any = None,
) -> tuple[str, str, str, str, str | None] | None:
    """标的 + 字段 + 阈值。双向区间外与一高一低两条链是同一把钥匙。"""
    symbol_text = _norm_symbol(symbol)
    field_text = str(field or "").strip()
    op_text = str(op or "").strip().lower()
    if not symbol_text or not field_text or op_text not in _OPS:
        return None
    if op_text in _RANGE_OPS:
        low = _norm_bound(value)
        high = _norm_bound(value2)
        if low is None or high is None or float(low) > float(high):
            return None
        kind = "outside" if op_text == "not_between" else "inside"
        return (symbol_text, field_text, kind, low, high)
    bound = _norm_bound(value)
    if bound is None:
        return None
    return (symbol_text, field_text, op_text, bound, None)


def _identity_from_spec(spec: PriceAlertSpec):
    return _price_identity(spec.symbol, spec.field, spec.op, spec.value, spec.value2)


def _load_json(value: Any) -> Any:
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return None
    return value


def _graph_nodes(definition: Any) -> list[dict[str, Any]]:
    parsed = _load_json(definition)
    if not isinstance(parsed, dict):
        return []
    params = parsed.get("params")
    graph = params.get("workflow") if isinstance(params, dict) else None
    if not isinstance(graph, dict):
        return []
    nodes = graph.get("nodes")
    if not isinstance(nodes, list):
        return []
    return [node for node in nodes if isinstance(node, dict)]


def _identity_from_definition(
    definition: Any,
    symbols: Any = None,
) -> tuple[str, str, str, str, str | None] | None:
    nodes = _graph_nodes(definition)
    watches: list[dict[str, Any]] = []
    indicators: list[dict[str, Any]] = []
    found_symbols: list[str] = []
    for node in nodes:
        kind = node.get("type")
        data = node.get("data") if isinstance(node.get("data"), dict) else {}
        if kind in {"product", "data_script"}:
            params = data.get("params") if isinstance(data.get("params"), dict) else {}
            symbol = str(data.get("symbol") or params.get("symbol") or "").strip()
            if symbol and symbol not in found_symbols:
                found_symbols.append(symbol)
        if kind not in {"watch", "indicator"}:
            continue
        bucket = watches if kind == "watch" else indicators
        bucket.append(data)
    conditions = watches or indicators
    if not conditions:
        return None
    fields = {str(item.get("field") or "").strip() for item in conditions}
    if len(fields) != 1:
        return None
    field = next(iter(fields))
    if not field:
        return None
    if len(found_symbols) == 1:
        symbol = found_symbols[0]
    else:
        fallback = _load_json(symbols)
        if not isinstance(fallback, list):
            fallback = []
        cleaned = [str(item).strip() for item in fallback if str(item).strip()]
        if found_symbols or len(cleaned) != 1:
            return None
        symbol = cleaned[0]
    parsed: list[dict[str, Any]] = []
    for item in conditions:
        op = str(item.get("op") or "").strip().lower()
        if op not in _OPS:
            return None
        parsed.append(item | {"op": op})
    if len(parsed) == 1:
        item = parsed[0]
        return _price_identity(
            symbol, field, item["op"], item.get("value"), item.get("value2")
        )
    lows = [item for item in parsed if item["op"] == "lt"]
    highs = [item for item in parsed if item["op"] == "gt"]
    if len(parsed) == 2 and len(lows) == 1 and len(highs) == 1:
        low = _norm_bound(lows[0].get("value"))
        high = _norm_bound(highs[0].get("value"))
        if low is None or high is None or float(low) >= float(high):
            return None
        return (_norm_symbol(symbol), field, "outside", low, high)
    return None


def _task_identity(row) -> tuple[str, str, str, str, str | None] | None:
    keys = row.keys() if hasattr(row, "keys") else []
    definition = row["definition"] if "definition" in keys else None
    symbols = row["symbols"] if "symbols" in keys else None
    return _identity_from_definition(definition, symbols)


def _find_same_price_alert(conn, user_id: int, bot_id: int, spec: PriceAlertSpec):
    wanted = _identity_from_spec(spec)
    if wanted is None or not hasattr(conn, "execute"):
        return None
    rows = conn.execute(
        "SELECT * FROM automation_task "
        "WHERE user_id = ? AND bot_id = ? AND task_type = ? "
        "ORDER BY id ASC",
        (int(user_id), int(bot_id), "workflow"),
    ).fetchall()
    fallback = None
    for row in rows:
        status = str(row["status"] or "active")
        if status not in _OPEN_PRICE_ALERT_STATUSES:
            continue
        if _task_identity(row) != wanted:
            continue
        if status == "active" and bool(row["enabled"]):
            return row
        if fallback is None:
            fallback = row
    return fallback


def _reused_price_alert_item(row, spec: PriceAlertSpec) -> dict[str, Any]:
    from .mybot_schedules import _schedule_item

    item = _schedule_item(row)
    enabled = bool(item.get("enabled"))
    status = str(item.get("status") or "")
    if enabled and status == "active":
        state = "仍在运行"
    elif status == "paused" or not enabled:
        state = "目前暂停着，没有重新打开"
    else:
        state = f"当前状态是{status}"
    phrase = _condition_phrase(
        spec.label, spec.symbol, spec.op, spec.value, spec.value2, spec.unit
    )
    channel = item.get("notify_channel") or spec.channel
    message = (
        f"已有相同到价提醒，沿用任务 {item['id']}（{item['name']}），{state}。"
        f"{phrase}。"
    )
    if channel and spec.channel and channel != spec.channel:
        message += f"通知仍走原来的渠道（{channel}）。"
    bot_id = item.get("bot_id")
    item.update(
        {
            "kind": "workflow",
            "task_type": item.get("task_type") or "workflow",
            "source": _SOURCE,
            "symbol": spec.symbol,
            "field": spec.field,
            "op": spec.op,
            "value": spec.value,
            "value2": spec.value2,
            "notify_channel": channel,
            "action": spec.action,
            "degraded": False,
            "reused": True,
            "created": False,
            "message": message,
        }
    )
    if item.get("plan_type") == "manual":
        # 库里的 none 会落成 interval，避免调度；回给模型时仍写成不按 cron 跑。
        item["schedule_type"] = "none"
        item["schedule_value"] = ""
    if bot_id is not None:
        item["watch_test_path"] = (
            f"/api/mybots/{int(bot_id)}/schedules/{int(item['id'])}/watch-test"
        )
    return item


def create_bot_price_alert(
    user_id: int,
    bot_id: int,
    *,
    text: str = "",
    symbol: str | None = None,
    field: str | None = None,
    op: str | None = None,
    value: int | float | None = None,
    value2: int | float | None = None,
    interval_sec: int | None = None,
    cooldown_sec: int | None = None,
    daily_limit: int | None = None,
    channel: str | None = None,
    name: str | None = None,
) -> dict[str, Any]:
    """校验通过后 ``insert_automation``。无法映射时降级定时，并写明原因。

    同一 bot 上已有未结束的相同标的和阈值时，返回那一条，不插入新行。
    """
    decision = interpret_price_alert(
        text,
        symbol=symbol,
        field=field,
        op=op,
        value=value,
        value2=value2,
        interval_sec=interval_sec,
        cooldown_sec=cooldown_sec,
        daily_limit=daily_limit,
        channel=channel,
        name=name,
    )
    if decision.kind == "clarify":
        raise HTTPException(status_code=400, detail=decision.message)
    if decision.kind in {"ignore", "degrade"}:
        reason = decision.message or "没有可编译的到价条件"
        if decision.kind == "ignore":
            reason = "没有到价条件，按定时提醒处理"
        return _degrade_schedule(
            user_id,
            bot_id,
            text=text,
            name=name,
            reason=reason,
        )
    spec = decision.spec
    assert spec is not None
    from .automation import insert_automation
    from .db import get_conn
    from .mybot_schedules import _require_schedule_bot

    with get_conn() as conn:
        _require_schedule_bot(conn, int(user_id), int(bot_id))
        existing = _find_same_price_alert(conn, int(user_id), int(bot_id), spec)
    if existing is not None:
        item = _reused_price_alert_item(existing, spec)
        logger.info(
            "price alert reused user_id=%s bot_id=%s task_id=%s symbol=%s",
            int(user_id),
            int(bot_id),
            item.get("id"),
            spec.symbol,
        )
        return item
    _ensure_channel(user_id, spec.channel)
    definition = compile_price_alert_definition(spec)
    created = insert_automation(
        int(user_id),
        name=spec.name,
        description=spec.description,
        task_type="workflow",
        schedule_type="none",
        schedule_value="",
        symbols=[spec.symbol],
        enabled=True,
        status="active",
        timezone="Asia/Shanghai",
        prompt=spec.prompt,
        notify_channel=spec.channel,
        definition=definition,
        source=_SOURCE,
        plan_type="manual",
        completion_policy="any_terminal",
        bot_id=int(bot_id),
    )
    from .mybot_schedules import _schedule_item

    item = _schedule_item(created)
    item.update(
        {
            "kind": "workflow",
            "task_type": "workflow",
            "plan_type": "manual",
            "schedule_type": "none",
            "schedule_value": "",
            "source": _SOURCE,
            "symbol": spec.symbol,
            "field": spec.field,
            "op": spec.op,
            "value": spec.value,
            "value2": spec.value2,
            "notify_channel": spec.channel,
            "action": spec.action,
            "degraded": False,
            "message": _created_message(spec, text),
            "watch_test_path": (
                f"/api/mybots/{int(bot_id)}/schedules/{int(created['id'])}/watch-test"
            ),
        }
    )
    if "试跑" not in item["message"]:
        item["message"] += f" 要确认现在是否到价，可试跑任务 {item['id']}。"
    return item


def apply_schedule_price_route(
    user_id: int,
    bot_id: int,
    *,
    text: str,
    name: str | None = None,
) -> dict[str, Any] | None:
    """``create_bot_schedule`` 的到价分流。``None`` 表示仍走定时。"""
    decision = interpret_price_alert(text)
    if decision.kind == "ignore":
        return None
    if decision.kind == "clarify":
        raise HTTPException(status_code=400, detail=decision.message)
    if decision.kind == "ready":
        return create_bot_price_alert(user_id, bot_id, text=text, name=name)
    return _degrade_schedule(
        user_id,
        bot_id,
        text=text,
        name=name,
        reason=decision.message,
    )


def price_alert_preempts_expert(text: str) -> PriceAlertDecision | None:
    """能本地编译的到价句。``None`` 表示不是到价短路候选。

    对话入口默认不再调用（Jev 已降级，到价交给 mybot agent 的
    ``create_bot_price_alert``）。``MYBOT_JEV_DEMOTED=0`` 回滚时，
    调用方仍可在打开 ExpertCall 之前用它短路。本函数不读 ROUTING / CUTOVER。
    """
    raw = _clean(text)
    if not raw:
        return None
    decision = interpret_price_alert(raw)
    if decision.kind in {"ready", "degrade"}:
        return decision
    if decision.kind == "clarify" and _price_attempt(raw) and not _analysis_without_threshold(raw):
        return decision
    return None


def fulfill_price_alert_turn(user_id: int, bot_id: int, text: str) -> dict[str, str] | None:
    """到价句本地编译。对话入口默认不调用。

    返回 ``None`` 时，回滚路径继续原来的专家/本地分流。
    ``create_bot_price_alert`` 仍是 mybot agent 的工具。
    """
    if price_alert_preempts_expert(text) is None:
        return None
    try:
        item = create_bot_price_alert(int(user_id), int(bot_id), text=text)
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, str) else "到价提醒没有创建"
        if exc.status_code >= 500 or exc.status_code == 404:
            return {"error": detail}
        return {"answer": detail}
    return {"answer": str(item.get("message") or "已处理到价提醒。")}


def preview_price_alert(text: str) -> dict[str, Any]:
    """编译预览，不落库。供一键确认前看条件。"""
    decision = interpret_price_alert(text)
    if decision.kind != "ready" or decision.spec is None:
        return {
            "kind": decision.kind,
            "message": decision.message,
            "created": False,
            "watches": [],
        }
    spec = decision.spec
    definition = compile_price_alert_definition(spec)
    from .workflow.lowering import lower_graph

    lowered = lower_graph(definition["params"]["workflow"])
    watches = []
    for node in lowered["nodes"]:
        if not isinstance(node, dict) or node.get("type") != "watch":
            continue
        data = node.get("data") or {}
        watches.append(
            {
                "id": node.get("id"),
                "scriptKey": data.get("scriptKey"),
                "field": data.get("field"),
                "op": data.get("op"),
                "value": data.get("value"),
                "value2": data.get("value2"),
                "action": data.get("action"),
                "offHours": data.get("offHours"),
            }
        )
    return {
        "kind": "ready",
        "created": False,
        "action": spec.action,
        "symbol": spec.symbol,
        "op": spec.op,
        "message": _created_message(spec, text, built=False),
        "watches": watches,
    }


def _degrade_schedule(
    user_id: int,
    bot_id: int,
    *,
    text: str,
    name: str | None,
    reason: str,
) -> dict[str, Any]:
    from .mybot_schedules import create_bot_schedule

    try:
        item = create_bot_schedule(
            int(user_id),
            int(bot_id),
            text=text,
            name=name,
            _skip_price_route=True,
            degrade_reason=reason,
        )
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, str) else "创建失败"
        raise HTTPException(
            status_code=exc.status_code,
            detail=f"已降级为提示词调度失败：{reason}。定时也没建成：{detail}",
        ) from exc
    item["degraded"] = True
    item["degrade_reason"] = reason
    item["kind"] = "schedule"
    message = str(item.get("message") or "")
    prefix = f"已降级为提示词调度：{reason}。"
    if prefix not in message:
        item["message"] = f"{prefix}{message}"
    return item


def _ensure_channel(user_id: int, channel: str) -> None:
    if channel == "mybot":
        return
    if _external_channel_enabled(user_id, channel):
        return
    label = {
        "wechat": "微信",
        "feishu": "飞书",
        "dingtalk": "钉钉",
        "email": "邮件",
        "qq": "QQ",
        "telegram": "Telegram",
    }.get(channel, channel)
    raise HTTPException(
        status_code=400,
        detail=(
            f"{label}还没配置，任务没有创建。请先绑定该渠道，或改说通知到当前 bot。"
        ),
    )


def _external_channel_enabled(user_id: int, platform: str) -> bool:
    from .db import get_conn, table_columns

    with get_conn() as conn:
        if "platform" not in table_columns(conn, "notification_channel"):
            return False
        row = conn.execute(
            "SELECT id FROM notification_channel "
            "WHERE user_id = ? AND enabled = 1 AND LOWER(platform) = ? LIMIT 1",
            (int(user_id), platform.lower()),
        ).fetchone()
    return row is not None


def _display_graph(spec: PriceAlertSpec) -> dict[str, Any]:
    if (
        spec.action == "notify_only"
        and spec.op == "not_between"
        and spec.value2 is not None
    ):
        return _dual_display_graph(spec)
    return _linear_display_graph(spec)


def _trigger_data(spec: PriceAlertSpec) -> dict[str, Any]:
    return {
        "intervalSec": spec.interval_sec,
        "dailyLimit": spec.daily_limit,
        "offHours": spec.off_hours,
        "cooldownSec": spec.cooldown_sec,
        "action": spec.action,
    }


def _linear_display_graph(spec: PriceAlertSpec) -> dict[str, Any]:
    indicator: dict[str, Any] = {
        "field": spec.field,
        "op": spec.op,
        "value": spec.value,
    }
    if spec.op in _RANGE_OPS:
        indicator["value2"] = spec.value2
    nodes = [
        {"id": "product", "type": "product", "data": {"symbol": spec.symbol}},
        {"id": "indicator", "type": "indicator", "data": indicator},
        {"id": "trigger", "type": "trigger", "data": _trigger_data(spec)},
        {"id": "prompt", "type": "prompt", "data": {"text": spec.prompt}},
        {"id": "output", "type": "output", "data": {"format": "markdown"}},
        {"id": "notify", "type": "notify", "data": {"channel": spec.channel}},
    ]
    edges = [
        {
            "id": f"e{index}",
            "source": nodes[index]["id"],
            "target": nodes[index + 1]["id"],
        }
        for index in range(len(nodes) - 1)
    ]
    return {"version": 1, "mode": "workflow", "nodes": nodes, "edges": edges}


def _dual_display_graph(spec: PriceAlertSpec) -> dict[str, Any]:
    """双向纯提醒：lt / gt 两条展示链进入同一个提示词。"""
    chains = (
        ("lt", "lt", spec.value),
        ("gt", "gt", spec.value2),
    )
    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, str]] = []
    for suffix, op, bound in chains:
        product, indicator, trigger = (
            f"product_{suffix}",
            f"indicator_{suffix}",
            f"trigger_{suffix}",
        )
        nodes.extend(
            [
                {
                    "id": product,
                    "type": "product",
                    "data": {"symbol": spec.symbol},
                },
                {
                    "id": indicator,
                    "type": "indicator",
                    "data": {"field": spec.field, "op": op, "value": bound},
                },
                {
                    "id": trigger,
                    "type": "trigger",
                    "data": _trigger_data(spec),
                },
            ]
        )
        edges.extend(
            [
                {"id": f"e_{suffix}_pi", "source": product, "target": indicator},
                {"id": f"e_{suffix}_it", "source": indicator, "target": trigger},
                {"id": f"e_{suffix}_tp", "source": trigger, "target": "prompt"},
            ]
        )
    nodes.extend(
        [
            {"id": "prompt", "type": "prompt", "data": {"text": spec.prompt}},
            {"id": "output", "type": "output", "data": {"format": "markdown"}},
            {"id": "notify", "type": "notify", "data": {"channel": spec.channel}},
        ]
    )
    edges.extend(
        [
            {"id": "e_prompt_output", "source": "prompt", "target": "output"},
            {"id": "e_output_notify", "source": "output", "target": "notify"},
        ]
    )
    return {"version": 1, "mode": "workflow", "nodes": nodes, "edges": edges}


def _spec_from_parts(
    text: str,
    *,
    symbol_info: tuple[str, str, str, str],
    field_name: str | None,
    op: str,
    value: int | float,
    value2: int | float | None,
    interval_sec: int,
    cooldown_sec: int,
    daily_limit: int,
    channel: str,
    name: str | None,
) -> PriceAlertSpec | PriceAlertDecision:
    symbol, default_field, label, unit = symbol_info
    field = (field_name or "").strip() or _field_from_text(text, symbol, default_field)
    if field == "gsr":
        unit = "倍"
    elif field.endswith("change_percent") or field == "change_percent":
        unit = "%"
    metal = symbol in _METAL_SYMBOLS
    if metal and field == "last":
        return PriceAlertDecision(
            "clarify",
            "伦敦金/银不用股票现价字段。现价请用 xau_usd 或 xag_usd。任务没有创建。",
        )
    if not metal and field in {"xau_usd", "xag_usd", "gsr"}:
        return PriceAlertDecision(
            "clarify",
            "这个指标只适用于伦敦金或伦敦银。任务没有创建。",
        )
    off_hours = metal
    title = (name or "").strip() or f"{label}到价提醒"
    description = text.strip() or _condition_phrase(
        label, symbol, op, value, value2, unit
    )
    action = "trigger_run" if _wants_harness(text) else "notify_only"
    prompt = _prompt_text(label, symbol, op, value, value2, unit, action=action)
    return PriceAlertSpec(
        symbol=symbol,
        field=field,
        op=op,
        value=value,
        value2=value2,
        interval_sec=interval_sec,
        daily_limit=daily_limit,
        off_hours=off_hours,
        cooldown_sec=cooldown_sec,
        channel=channel,
        label=label,
        unit=unit,
        name=title[:64],
        prompt=prompt,
        description=description[:500],
        action=action,
    )


def _created_message(spec: PriceAlertSpec, text: str, *, built: bool = True) -> str:
    lead = (
        "已建成到价工作流，不是定时提示词"
        if built
        else "将建成到价工作流，不是定时提示词"
    )
    hours = "贵金属全天检查。" if spec.off_hours else "只在交易时段检查。"
    extra = ""
    if text and any(cue in text for cue in ("写一篇", "研报", "走势分析")):
        extra = "原话里的分析要求没有做成研报，只保留到价提醒。"
    if spec.action == "notify_only":
        delivery = f"命中后直接发提醒到当前 bot（{spec.channel}），不调用模型。"
        if spec.op == "not_between":
            delivery += "低于和高于分成两条条件，提醒里会写清方向。"
    else:
        delivery = f"命中后用极短说明写清方向和现价，再发到当前 bot（{spec.channel}）。"
    return (
        f"{lead}：{_condition_phrase(spec.label, spec.symbol, spec.op, spec.value, spec.value2, spec.unit)}。"
        f"每 {spec.interval_sec} 秒检查，冷却 {spec.cooldown_sec} 秒。"
        f"未命中不写提醒。{delivery}{hours}{extra}"
    )


def _condition_phrase(
    label: str,
    symbol: str,
    op: str,
    value: int | float,
    value2: int | float | None,
    unit: str,
) -> str:
    if op == "not_between":
        return (
            f"{label}（{symbol}）现价离开 {_num_text(value)}–{_num_text(value2)} {unit}"
            f"（低于 {_num_text(value)} 或高于 {_num_text(value2)}）"
        )
    if op == "between":
        return (
            f"{label}（{symbol}）现价位于 {_num_text(value)}–{_num_text(value2)} {unit}"
        )
    return f"{label}（{symbol}）现价{_OP_WORD.get(op, op)} {_num_text(value)} {unit}"


def _prompt_text(
    label: str,
    symbol: str,
    op: str,
    value: int | float,
    value2: int | float | None,
    unit: str,
    *,
    action: str,
) -> str:
    phrase = _condition_phrase(label, symbol, op, value, value2, unit)
    if action == "notify_only":
        return f"{phrase}。命中后直接通知，不要调用模型，不要写研报。"
    return (
        f"{phrase}。"
        "只用两三句中文写清穿越方向、现价和报价时点。"
        "不要写研报，不要展开走势分析。"
    )


def _wants_harness(text: str) -> bool:
    return any(cue in (text or "") for cue in _HARNESS_CUES)


def _field_from_text(text: str, symbol: str, default_field: str) -> str:
    if "金银比" in text and symbol in _METAL_SYMBOLS:
        return "gsr"
    if "涨跌幅" in text:
        if symbol == "XAUUSD":
            return "xau_change_percent"
        if symbol == "XAGUSD":
            return "xag_change_percent"
        return "change_percent"
    return default_field


def _explicit_ready(
    symbol: str | None,
    op: str | None,
    value: int | float | None,
    value2: int | float | None,
) -> bool:
    if not (symbol or "").strip() or not (op or "").strip() or value is None:
        return False
    if op in _RANGE_OPS and value2 is None:
        return False
    return True


def _price_attempt(text: str) -> bool:
    if _comparisons(text) or _BETWEEN_RE.search(text):
        return True
    if _symbols_quiet(text) and any(cue in text for cue in _WATCH_CUES):
        return True
    return False


def _analysis_without_threshold(text: str) -> bool:
    return any(cue in text for cue in _ANALYSIS_CUES) and not _comparisons(text)


def _wants_periodic_essay(text: str) -> bool:
    return "每" in text and any(cue in text for cue in ("写一篇", "写分析", "研报"))


def _symbols_quiet(text: str) -> list[tuple[str, str, str, str]]:
    try:
        return _symbols(text)
    except HTTPException:
        return []


def _symbols(text: str) -> list[tuple[str, str, str, str]]:
    """返回 (symbol, field, label, unit)，按出现顺序，同一代码只留一次。"""
    occupied: list[tuple[int, int]] = []
    found: list[tuple[int, tuple[str, str, str, str]]] = []
    for match in _TICKER_RE.finditer(text):
        ticker = match.group(1).upper()
        field = "xau_usd" if ticker == "XAUUSD" else "xag_usd"
        label = "伦敦金" if ticker == "XAUUSD" else "伦敦银"
        found.append((match.start(), (ticker, field, label, "美元/盎司")))
        occupied.append(match.span())
    for alias, symbol, field, label, unit in sorted(
        _ALIASES, key=lambda item: len(item[0]), reverse=True
    ):
        start = 0
        while True:
            index = text.find(alias, start)
            if index < 0:
                break
            span = (index, index + len(alias))
            if not _overlaps(span, occupied):
                found.append((index, (symbol, field, label, unit)))
                occupied.append(span)
            start = index + len(alias)
    for match in _ASHARE_RE.finditer(text):
        if _overlaps(match.span(), occupied):
            continue
        from templates.task_scripts._common import normalize_security

        code, _market = normalize_security(match.group(0))
        found.append((match.start(), (code, "last", code, "元")))
        occupied.append(match.span())
    if not any(item[1][0] == "XAUUSD" for item in found) and re.search(
        r"黄金|金价", text
    ):
        thresholds = [item[1] for item in _comparisons(text)]
        if thresholds and max(thresholds) >= 1000:
            found.append((len(text), ("XAUUSD", "xau_usd", "伦敦金", "美元/盎司")))
        elif not found:
            raise HTTPException(
                status_code=400,
                detail="请说明是伦敦金（XAUUSD）还是国内金价。任务没有创建。",
            )
    ordered = [item[1] for item in sorted(found, key=lambda item: item[0])]
    unique: list[tuple[str, str, str, str]] = []
    seen: set[str] = set()
    for item in ordered:
        if item[0] in seen:
            continue
        seen.add(item[0])
        unique.append(item)
    return unique


def _pick_symbol(
    found: list[tuple[str, str, str, str]],
    explicit: str | None,
) -> tuple[str, str, str, str] | PriceAlertDecision:
    if explicit:
        resolved = _resolve_explicit_symbol(explicit)
        if resolved is None:
            return PriceAlertDecision(
                "clarify",
                f"认不出标的 {explicit}。任务没有创建。",
            )
        if found and all(item[0] != resolved[0] for item in found):
            return PriceAlertDecision(
                "clarify",
                "原话里的标的和参数不一致。任务没有创建。",
            )
        return resolved
    return found[0]


def _resolve_explicit_symbol(raw: str) -> tuple[str, str, str, str] | None:
    text = raw.strip()
    if not text:
        return None
    upper = text.upper()
    if upper in {"XAUUSD", "XAU"}:
        return ("XAUUSD", "xau_usd", "伦敦金", "美元/盎司")
    if upper in {"XAGUSD", "XAG"}:
        return ("XAGUSD", "xag_usd", "伦敦银", "美元/盎司")
    for alias, symbol, field, label, unit in _ALIASES:
        if text == alias:
            return (symbol, field, label, unit)
    if re.fullmatch(r"\d{6}(?:\.(?:SH|SZ|BJ))?", upper):
        from templates.task_scripts._common import normalize_security

        code, _market = normalize_security(upper)
        return (code, "last", code, "元")
    return None


def _comparisons(text: str) -> list[tuple[str, int | float]]:
    found: list[tuple[str, int | float]] = []
    for match in _CMP_RE.finditer(text):
        word = match.group(1)
        if word == "不到" and text[match.end() :].lstrip()[:1] == "点":
            continue
        number = _parse_num(match.group(2))
        if number is None:
            continue
        found.append((_CMP_OP[word], number))
    for match in _SIDE_RE.finditer(text):
        number = _parse_num(match.group(1))
        if number is None:
            continue
        found.append((_SIDE_OP[match.group(2)], number))
    between = _BETWEEN_RE.search(text)
    if between and not found:
        left = _parse_num(between.group(2))
        right = _parse_num(between.group(3))
        if left is None or right is None:
            return found
        op = "not_between" if between.group(1) == "不在" else "between"
        low, high = (left, right) if left <= right else (right, left)
        found.append((op, low))
        found.append(("value2", high))
    return found


def _condition(
    comparisons: list[tuple[str, int | float]],
    *,
    op: str | None,
    value: int | float | None,
    value2: int | float | None,
) -> tuple[str, int | float, int | float | None] | PriceAlertDecision:
    if op:
        cleaned = op.strip().lower()
        if cleaned not in _OPS:
            return PriceAlertDecision(
                "clarify", f"不支持的比较条件 {op}。任务没有创建。"
            )
        if value is None:
            return PriceAlertDecision("clarify", "请给出阈值。任务没有创建。")
        if cleaned in _RANGE_OPS and value2 is None:
            return PriceAlertDecision("clarify", "区间条件需要上下界。任务没有创建。")
        if cleaned in _RANGE_OPS and value > value2:
            return PriceAlertDecision(
                "clarify",
                "区间下界不能大于上界。任务没有创建。",
            )
        return cleaned, value, value2 if cleaned in _RANGE_OPS else None
    ranged = [item for item in comparisons if item[0] == "value2"]
    plain = [item for item in comparisons if item[0] != "value2"]
    if len(plain) == 1 and plain[0][0] in _RANGE_OPS and ranged:
        return plain[0][0], plain[0][1], ranged[0][1]
    lts = [item[1] for item in plain if item[0] == "lt"]
    gts = [item[1] for item in plain if item[0] == "gt"]
    if len(lts) == 1 and len(gts) == 1 and len(plain) == 2:
        if lts[0] < gts[0]:
            return "not_between", lts[0], gts[0]
        if lts[0] > gts[0]:
            return PriceAlertDecision(
                "clarify",
                "双向提醒要写成「低于较低价、高于较高价」，例如低于 4000、高于 4200。任务没有创建。",
            )
        return PriceAlertDecision(
            "clarify", "两个阈值相同，没法组成区间。任务没有创建。"
        )
    if len(plain) == 1 and plain[0][0] not in _RANGE_OPS:
        return plain[0][0], plain[0][1], None
    if not plain:
        return PriceAlertDecision(
            "clarify",
            "阈值是多少？例如低于 4000，或低于 4000 且高于 4200。任务没有创建。",
        )
    return PriceAlertDecision(
        "clarify",
        "一句话里只支持一个价格条件，或一组「低于 / 高于」双向阈值。任务没有创建。",
    )


def _cadence(
    text: str,
    interval_sec: int | None,
    cooldown_sec: int | None,
    daily_limit: int | None,
) -> tuple[int, int, int] | PriceAlertDecision:
    interval = interval_sec if interval_sec is not None else _interval_from_text(text)
    cooldown = cooldown_sec if cooldown_sec is not None else _cooldown_from_text(text)
    limit = daily_limit if daily_limit is not None else _daily_limit_from_text(text)
    if interval < 60:
        return PriceAlertDecision("clarify", "检查间隔至少 60 秒。任务没有创建。")
    if cooldown < 0:
        return PriceAlertDecision("clarify", "冷却不能是负数。任务没有创建。")
    if limit < 0 or limit > 100:
        return PriceAlertDecision("clarify", "每日次数要在 0 到 100。任务没有创建。")
    return interval, cooldown, limit


def _interval_from_text(text: str) -> int:
    matched = re.search(r"每\s*(\d+)\s*秒", text)
    if matched:
        return int(matched.group(1))
    matched = re.search(r"每\s*(\d+)\s*分钟", text)
    if matched:
        return int(matched.group(1)) * 60
    if re.search(r"每\s*分钟", text):
        return 60
    matched = re.search(r"每\s*(\d+)\s*小时", text)
    if matched:
        return int(matched.group(1)) * 3600
    return _DEFAULT_INTERVAL_SEC


def _cooldown_from_text(text: str) -> int:
    matched = re.search(r"冷却\s*(\d+)\s*秒", text)
    if matched:
        return int(matched.group(1))
    matched = re.search(r"冷却\s*(\d+)\s*分钟", text)
    if matched:
        return int(matched.group(1)) * 60
    matched = re.search(r"冷却\s*(\d+)\s*小时", text)
    if matched:
        return int(matched.group(1)) * 3600
    return _DEFAULT_COOLDOWN_SEC


def _daily_limit_from_text(text: str) -> int:
    matched = re.search(r"每(?:天|日)(?:最多)?\s*(\d+)\s*次", text)
    if matched:
        return int(matched.group(1))
    return 0


def _channel(text: str, explicit: str | None) -> str | PriceAlertDecision:
    if explicit:
        mapped = _CHANNEL_ALIASES.get(explicit.strip().lower()) or _CHANNEL_ALIASES.get(
            explicit.strip()
        )
        if mapped is None:
            return PriceAlertDecision(
                "clarify",
                f"不支持的通知渠道 {explicit}。任务没有创建。",
            )
        return mapped
    found: list[str] = []
    lowered = text.lower()
    for word, channel in _CHANNEL_WORDS:
        if word.lower() in lowered and channel not in found:
            found.append(channel)
    if re.search(r"(?<![A-Za-z])qq(?![A-Za-z])", lowered) and "qq" not in found:
        found.append("qq")
    if re.search(r"当前\s*bot|这个\s*bot|mybot", lowered) and "mybot" not in found:
        found.append("mybot")
    if len(found) > 1:
        return PriceAlertDecision("clarify", "请只选一个通知渠道。任务没有创建。")
    if found:
        return found[0]
    return "mybot"


def _clean(text: str) -> str:
    return re.sub(r"\s+", "", str(text or "")).replace("：", ":")


def _parse_num(raw: str) -> int | float | None:
    try:
        value = float(str(raw).replace(",", ""))
    except (TypeError, ValueError):
        return None
    if not math.isfinite(value):
        return None
    if value.is_integer():
        return int(value)
    return value


def _num_text(value: int | float | None) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _overlaps(span: tuple[int, int], occupied: list[tuple[int, int]]) -> bool:
    start, end = span
    return any(start < right and end > left for left, right in occupied)
