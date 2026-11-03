# -*- coding: utf-8 -*-
"""一句到价提醒 → 产品 / 指标 / 触发展示图。

映射（展示图，禁止手写运行图）：

- 标的 → ``product.data.symbol``。伦敦金 / XAUUSD；伦敦银 / XAGUSD；
  A 股、港股、美股交给 ``normalize_security``（``600519.SH`` / ``00700.HK`` /
  ``AAPL`` / ``BRK.B``）。茅台固定为 ``600519.SH``。报价单位跟市场：
  A 股元、港股港元、美股美元。归一后的代码足够让 ``tech_snapshot`` 和
  交易时段自己判断市场，展示图不另写 ``market``。
- 条件 → ``indicator``。字段只认 ``tech_snapshot`` / ``metals_snapshot`` 的
  非 meta 输出：现价仍是 ``last`` / ``xau_usd`` / ``xag_usd``，量能、均线、
  MACD、状态和金属六因子走同一条产品→指标→触发链。数值用比较和区间；
  状态只用 ``eq`` / ``ne``，值必须是该输出的 options。低于 A 且高于 B
  在规格里仍是 ``op=not_between``，``value`` 为下界、``value2`` 为上界。
  认不出的指标直接澄清，不落回现价。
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
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from typing import Any

from fastapi import HTTPException

from .price_alert_fields import (
    IndicatorMatch,
    bind_condition,
    display_unit,
    field_spec,
    indicator_family_hint,
    indicator_latin_tokens,
    is_spot_field,
    resolve_indicator,
    subject_label,
    value_label,
)

_SOURCE = "mybot_workflow"
_DEFAULT_INTERVAL_SEC = 300
_DEFAULT_COOLDOWN_SEC = 1800
_RANGE_OPS = frozenset({"between", "not_between"})
_OPS = frozenset({"gt", "gte", "lt", "lte", "eq", "ne", "between", "not_between"})
_METAL_SYMBOLS = frozenset({"XAUUSD", "XAGUSD"})
_NUM = r"(?:\d{1,3}(?:,\d{3})+|\d+(?:\.\d+)?)"
_CMP_RE = re.compile(
    rf"(大于等于|小于等于|不低于|不超过|不高于|不少于|大于|小于|低于|少于|跌破|跌穿|跌到|不到|高于|超过|涨过|涨破|涨到|突破|站上)\s*({_NUM})"
)
_SIDE_RE = re.compile(rf"({_NUM})\s*(以下|以上|之下|之上)")
_BETWEEN_RE = re.compile(rf"(不在|在)\s*({_NUM})\s*(?:到|至|~|～|—|－|-)\s*({_NUM})")
_CMP_OP = {
    "大于等于": "gte",
    "不低于": "gte",
    "不少于": "gte",
    "小于等于": "lte",
    "不超过": "lte",
    "不高于": "lte",
    "大于": "gt",
    "超过": "gt",
    "小于": "lt",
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
# 形态交给 normalize_security。顺序：交易所前后缀、带点的美股、裸代码。
_SECURITY_RE = re.compile(
    r"(?<![A-Za-z0-9])("
    r"(?:SH|SZ|BJ|HK)\d{1,6}"
    r"|\d{1,6}\.(?:SH|SZ|BJ|HK)"
    r"|[A-Za-z][A-Za-z0-9]*(?:[.\-][A-Za-z0-9]+)+"
    r"|[A-Za-z]{3,5}(?:\.US)?"
    r"|\d{4,6}"
    r")(?![A-Za-z0-9])",
    re.IGNORECASE,
)
_QUOTE_UNIT = {"A": "元", "HK": "港元", "US": "美元"}
_SYMBOL_SPLIT_RE = re.compile(r"和|与|以及|跟|，|,|、")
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
    value: int | float | str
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
    value: int | float | str | None = None,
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
    family_hint = indicator_family_hint(raw) if raw else None
    if not raw and not explicit:
        return PriceAlertDecision("clarify", "请说要盯的标的和价格。")
    if raw and not explicit and _wants_periodic_essay(raw):
        return PriceAlertDecision("degrade", "这是定时写分析，不是单条件到价")
    if raw and not explicit and not _price_attempt(raw) and family_hint is None:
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
        if family_hint != "metal":
            return PriceAlertDecision("clarify", str(exc.detail))
        found = []
    if len({item[0] for item in found}) > 1 and not symbol:
        return PriceAlertDecision("degrade", "多个标的还不能编成一条到价工作流")
    if not found and not symbol and family_hint == "metal":
        found = [_metal_symbol(raw)]
    if not found and not symbol:
        return PriceAlertDecision(
            "clarify",
            "要盯哪个标的？例如伦敦金、600519、00700.HK 或 AAPL。任务没有创建。",
        )
    chosen = _pick_symbol(found, symbol)
    if isinstance(chosen, PriceAlertDecision):
        return chosen
    comparisons = _comparisons(raw) if raw else []
    explicit_field = (field or "").strip()
    mention = _mention_for(raw, chosen[0], bool(comparisons))
    if isinstance(mention, PriceAlertDecision) and not explicit_field:
        return mention
    if isinstance(mention, PriceAlertDecision):
        mention = None
    if (
        explicit_field
        and isinstance(mention, IndicatorMatch)
        and mention.field is not None
        and mention.field.path != explicit_field.lower()
    ):
        return PriceAlertDecision(
            "clarify",
            "原话里的指标和 field 参数不一致。任务没有创建。",
        )
    built = _resolved_condition(
        comparisons,
        mention if isinstance(mention, IndicatorMatch) else None,
        op=op,
        value=value,
        value2=value2,
    )
    if isinstance(built, PriceAlertDecision):
        return built
    resolved_op, resolved_value, resolved_value2 = built
    cadence = _cadence(raw, interval_sec, cooldown_sec, daily_limit)
    if isinstance(cadence, PriceAlertDecision):
        return cadence
    resolved_channel = _channel(raw, channel)
    if isinstance(resolved_channel, PriceAlertDecision):
        return resolved_channel
    chosen_field = explicit_field or (
        mention.field.path
        if isinstance(mention, IndicatorMatch) and mention.field is not None
        else None
    )
    spec = _spec_from_parts(
        raw,
        symbol_info=chosen,
        field_name=chosen_field,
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


def create_bot_price_alert(
    user_id: int,
    bot_id: int,
    *,
    text: str = "",
    symbol: str | None = None,
    field: str | None = None,
    op: str | None = None,
    value: int | float | str | None = None,
    value2: int | float | None = None,
    interval_sec: int | None = None,
    cooldown_sec: int | None = None,
    daily_limit: int | None = None,
    channel: str | None = None,
    name: str | None = None,
    turn=None,
    stage: bool = False,
    commit: bool = True,
    run_id: int | None = None,
) -> dict[str, Any]:
    """编译监控条件。没有用户确认记录时不写入，只提出确认卡。

    确认后按同一标的、字段、比较、阈值和渠道复用，不另插一行。
    """

    from .mybot_schedules import _ensure_schedule_bot
    from .mybot_task_dedupe import find_reusable_bot_task, price_condition_from_spec
    from .mybot_task_gate import (
        ApprovalRequired,
        fingerprint_for,
        lookup_approved,
        refuse_unless_user_turn,
        stage_approval,
    )

    refuse_unless_user_turn(turn)
    _ensure_schedule_bot(int(user_id), int(bot_id))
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
            turn=turn,
            stage=stage,
            commit=commit,
            run_id=run_id,
        )
    spec = decision.spec
    assert spec is not None
    _ensure_channel(user_id, spec.channel)
    condition = price_condition_from_spec(spec)
    fingerprint = fingerprint_for(condition)
    approval = None
    if commit:
        approval = lookup_approved(int(user_id), int(bot_id), "price_alert", fingerprint)
    if approval is None:
        if not stage:
            raise ApprovalRequired(
                {"message": "需要用户确认后才能创建到价提醒。确认前不会写入。"}
            )
        existing = find_reusable_bot_task(int(user_id), int(bot_id), condition)
        summary = _created_message(spec, text, built=False)
        reuse_id = int(existing["id"]) if existing else None
        if existing is not None:
            message = _reuse_card(existing, summary, kind="price")
        else:
            message = summary
        raise ApprovalRequired(
            stage_approval(
                user_id=int(user_id),
                bot_id=int(bot_id),
                kind="price_alert",
                fingerprint=fingerprint,
                payload=_price_payload(text, spec),
                message=message,
                reuse_task_id=reuse_id,
                run_id=run_id,
            )
        )
    return _write_price_alert(int(user_id), int(bot_id), spec, text, approval)


def commit_approved_price_alert(
    user_id: int,
    bot_id: int,
    payload: dict,
    approval: dict,
) -> dict[str, Any]:
    """确认接口落库。条件以确认卡里冻结的内容为准。"""

    spec = _spec_from_payload(payload)
    text = str(payload.get("text") or "")
    return _write_price_alert(int(user_id), int(bot_id), spec, text, approval)


def _spec_from_payload(payload: dict) -> PriceAlertSpec:
    decision = interpret_price_alert(
        str(payload.get("text") or ""),
        symbol=payload.get("symbol") or None,
        field=payload.get("field") or None,
        op=payload.get("op") or None,
        value=payload.get("value"),
        value2=payload.get("value2"),
        interval_sec=payload.get("interval_sec"),
        cooldown_sec=payload.get("cooldown_sec"),
        daily_limit=payload.get("daily_limit"),
        channel=payload.get("channel") or None,
        name=payload.get("name") or None,
    )
    if decision.kind != "ready" or decision.spec is None:
        raise HTTPException(status_code=409, detail="确认时没法再编成到价条件，任务没有写入。")
    return decision.spec


def _price_payload(text: str, spec: PriceAlertSpec) -> dict[str, Any]:
    return {
        "text": text,
        "symbol": spec.symbol,
        "field": spec.field,
        "op": spec.op,
        "value": spec.value,
        "value2": spec.value2,
        "interval_sec": spec.interval_sec,
        "cooldown_sec": spec.cooldown_sec,
        "daily_limit": spec.daily_limit,
        "channel": spec.channel,
        "name": spec.name,
    }


def _reuse_card(existing: dict, summary: str, *, kind: str) -> str:
    paused = str(existing.get("status") or "") == "paused" or not bool(existing.get("enabled"))
    if paused:
        lead = "这条提醒已经有了，只是停着。确认后会重新启用"
    elif kind == "price":
        lead = "这条提醒已经在了。确认后会按这句话更新检查方式"
    else:
        lead = "这条提醒已经在了。确认后会按这句话更新"
    return f"{lead}：{summary}"


def _write_price_alert(
    user_id: int,
    bot_id: int,
    spec: PriceAlertSpec,
    text: str,
    approval: dict,
) -> dict[str, Any]:
    from .mybot_task_dedupe import price_condition_from_spec
    from .mybot_task_gate import assert_user_grant, consume_approval, fingerprint_for

    fingerprint = fingerprint_for(price_condition_from_spec(spec))
    assert_user_grant(approval, kind="price_alert", fingerprint=fingerprint)
    reuse_id = approval.get("reuse_task_id")
    if reuse_id:
        reused = _reuse_price_alert(user_id, bot_id, int(reuse_id), spec, text)
        if reused is not None:
            consume_approval(int(approval["id"]), int(reused["id"]))
            return reused
    item = _insert_price_alert_row(user_id, bot_id, spec, text)
    consume_approval(int(approval["id"]), int(item["id"]))
    return item


def _insert_price_alert_row(
    user_id: int,
    bot_id: int,
    spec: PriceAlertSpec,
    text: str,
) -> dict[str, Any]:
    """调用方必须已经拿着用户确认。这里才 INSERT。"""

    definition = compile_price_alert_definition(spec)
    from .automation import insert_automation
    from .db import get_conn
    from .mybot_schedules import _require_schedule_bot, _schedule_item

    with get_conn() as conn:
        _require_schedule_bot(conn, int(user_id), int(bot_id))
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
    item = _schedule_item(created)
    item.update(_price_item_fields(bot_id, spec, created["id"]))
    item["degraded"] = False
    item["reused"] = False
    item["updated"] = False
    item["message"] = _created_message(spec, text)
    if "试跑" not in item["message"]:
        item["message"] += f" 要确认现在是否到价，可试跑任务 {item['id']}。"
    return item


def _reuse_price_alert(
    user_id: int,
    bot_id: int,
    task_id: int,
    spec: PriceAlertSpec,
    text: str,
) -> dict[str, Any] | None:
    from .automation import _row_to_dict
    from .db import get_conn
    from .mybot_schedules import _schedule_item
    from .mybot_task_dedupe import update_reusable_bot_task

    with get_conn() as conn:
        row = conn.execute(
            "SELECT * FROM automation_task WHERE id = ? AND user_id = ? AND bot_id = ?",
            (int(task_id), int(user_id), int(bot_id)),
        ).fetchone()
    if row is None:
        return None
    task = _row_to_dict(row)
    if str(task.get("status") or "") not in {"active", "paused"}:
        return None
    created, updated, reenabled = update_reusable_bot_task(
        int(user_id),
        task,
        name=spec.name,
        description=spec.description,
        prompt=spec.prompt,
        notify_channel=spec.channel,
        symbols=[spec.symbol],
        definition=compile_price_alert_definition(spec),
        change_note="复用同条件到价任务",
    )
    item = _schedule_item(created)
    item.update(_price_item_fields(bot_id, spec, int(created["id"])))
    item["degraded"] = False
    item["reused"] = True
    item["updated"] = bool(updated or reenabled)
    item["message"] = _created_message(
        spec, text, reused=True, reenabled=reenabled, task_id=int(created["id"])
    )
    if "试跑" not in item["message"]:
        item["message"] += f" 要确认现在是否到价，可试跑任务 {item['id']}。"
    return item


def _price_item_fields(bot_id: int, spec: PriceAlertSpec, task_id: int) -> dict[str, Any]:
    return {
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
        "watch_test_path": (
            f"/api/mybots/{int(bot_id)}/schedules/{int(task_id)}/watch-test"
        ),
    }


def apply_schedule_price_route(
    user_id: int,
    bot_id: int,
    *,
    text: str,
    name: str | None = None,
) -> dict[str, Any] | None:
    """到价分流不再静默落库。``None`` 表示仍走定时提案。

    ready / degrade 直接拒绝写入。创建必须走带确认记录的
    ``create_bot_price_alert`` / ``create_bot_schedule``。
    """

    del user_id, bot_id, name
    decision = interpret_price_alert(text)
    if decision.kind == "ignore":
        return None
    if decision.kind == "clarify":
        raise HTTPException(status_code=400, detail=decision.message)
    raise HTTPException(
        status_code=409,
        detail="到价或降级提醒不能直接创建，需要用户确认。任务没有写入。",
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
    """回滚路径上的到价短路。只出确认卡，不静默 INSERT。

    返回 ``None`` 时，回滚路径继续原来的专家/本地分流。
    ``create_bot_price_alert`` 仍是 mybot agent 的工具。本函数不读 ROUTING / CUTOVER。
    """
    if price_alert_preempts_expert(text) is None:
        return None
    from .mybot_task_gate import USER_TURN, ApprovalRequired, SelfTalkDenied

    try:
        create_bot_price_alert(
            int(user_id),
            int(bot_id),
            text=text,
            turn=USER_TURN,
            stage=True,
            commit=False,
        )
    except ApprovalRequired as exc:
        return {"answer": str(exc.card.get("message") or "请确认后再创建到价提醒。")}
    except SelfTalkDenied as exc:
        return {"answer": str(exc)}
    except HTTPException as exc:
        detail = exc.detail if isinstance(exc.detail, str) else "到价提醒没有创建"
        if exc.status_code >= 500 or exc.status_code == 404:
            return {"error": detail}
        return {"answer": detail}
    return {"answer": "请确认后再创建到价提醒。"}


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
    turn=None,
    stage: bool = False,
    commit: bool = True,
    run_id: int | None = None,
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
            turn=turn,
            stage=stage,
            commit=commit,
            run_id=run_id,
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


def _mention_for(
    text: str, symbol: str, has_comparison: bool
) -> IndicatorMatch | PriceAlertDecision | None:
    if not text:
        return None
    kind = "metal" if symbol in _METAL_SYMBOLS else "stock"
    mention = resolve_indicator(
        _mask_symbol_text(text),
        kind=kind,
        symbol=symbol,
        has_comparison=has_comparison,
        symbol_known=True,
    )
    if mention is None:
        return None
    if mention.message:
        return PriceAlertDecision("clarify", mention.message)
    return mention


def _resolved_condition(
    comparisons: list[tuple[str, int | float]],
    mention: IndicatorMatch | None,
    *,
    op: str | None,
    value: int | float | str | None,
    value2: int | float | None,
) -> tuple[str, int | float | str, int | float | None] | PriceAlertDecision:
    if (
        mention is not None
        and mention.option_value
        and value is None
        and (not op or op.strip().lower() in {"eq", "ne"})
    ):
        if comparisons and mention.field is not None and mention.field.state:
            return PriceAlertDecision(
                "clarify",
                f"{mention.field.label}是状态，请说等于或不等于，不要和数字阈值写在一起。任务没有创建。",
            )
        use_op = "ne" if mention.negated or (op or "").strip().lower() == "ne" else "eq"
        return use_op, mention.option_value, None
    if (
        mention is not None
        and mention.field is not None
        and not mention.field.state
        and not op
        and not comparisons
    ):
        return PriceAlertDecision(
            "clarify",
            f"请给出{mention.field.label}的阈值。任务没有创建。",
        )
    return _condition(comparisons, op=op, value=value, value2=value2)


def _metal_symbol(text: str) -> tuple[str, str, str, str]:
    lowered = text.lower()
    has_silver = "银" in text or "xag" in lowered
    has_gold = "金" in text or "xau" in lowered
    if has_silver and not has_gold:
        return ("XAGUSD", "xag_usd", "伦敦银", "美元/盎司")
    return ("XAUUSD", "xau_usd", "伦敦金", "美元/盎司")


def _spec_from_parts(
    text: str,
    *,
    symbol_info: tuple[str, str, str, str],
    field_name: str | None,
    op: str,
    value: int | float | str,
    value2: int | float | None,
    interval_sec: int,
    cooldown_sec: int,
    daily_limit: int,
    channel: str,
    name: str | None,
) -> PriceAlertSpec | PriceAlertDecision:
    symbol, default_field, label, fallback_unit = symbol_info
    raw_field = (field_name or "").strip() or _field_from_text(text, symbol, default_field)
    bound = bind_condition(
        symbol=symbol,
        field_name=raw_field,
        op=op,
        value=value,
        value2=value2,
    )
    if isinstance(bound, str):
        return PriceAlertDecision("clarify", bound)
    field_info, op, value, value2 = bound
    unit = display_unit(field_info, fallback_unit)
    off_hours = symbol in _METAL_SYMBOLS
    if (name or "").strip():
        title = name.strip()
    elif is_spot_field(field_info.path):
        title = f"{label}到价提醒"
    else:
        short = (
            value_label(field_info, value)
            if field_info.state
            else subject_label(field_info)
        )
        title = f"{label}{short}提醒"
    action = "trigger_run" if _wants_harness(text) else "notify_only"
    phrase = _condition_phrase(label, symbol, field_info.path, op, value, value2, unit)
    description = text.strip() or phrase
    prompt = _prompt_text(phrase, field_info.path, action=action)
    return PriceAlertSpec(
        symbol=symbol,
        field=field_info.path,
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


def _public_name(label: str, symbol: str) -> str:
    raw = (label or "").strip()
    bare = symbol
    matched = re.fullmatch(r"(\d{5,6})\.(?:SH|SZ|HK)", symbol or "", re.IGNORECASE)
    if matched:
        bare = matched.group(1)
    if not raw:
        return bare
    folded = raw.upper().replace(" ", "")
    aliases = {symbol.upper().replace(" ", ""), bare.upper()}
    if matched:
        aliases.add(f"{bare.upper()}.SH")
        aliases.add(f"{bare.upper()}.SZ")
        aliases.add(f"{bare.upper()}.HK")
    if folded in aliases:
        return bare
    return raw


def _with_unit(number: str, unit: str) -> str:
    text = (unit or "").strip()
    if not number:
        return text
    if not text:
        return number
    return f"{number} {text}"


def _every_phrase(seconds: int) -> str:
    span = max(int(seconds or 0), 0)
    if span >= 3600 and span % 3600 == 0:
        return f"约每 {span // 3600} 小时"
    if span >= 60 and span % 60 == 0:
        return f"约每 {span // 60} 分钟"
    return f"约每 {span} 秒"


def _cool_phrase(seconds: int) -> str:
    span = max(int(seconds or 0), 0)
    if span >= 3600 and span % 3600 == 0:
        amount, unit = span // 3600, "小时"
    elif span >= 60 and span % 60 == 0:
        amount, unit = span // 60, "分钟"
    else:
        amount, unit = span, "秒"
    return f"触发后 {amount} {unit}内不再响"


def _human_condition(spec: PriceAlertSpec) -> str:
    kind = "metal" if spec.symbol in _METAL_SYMBOLS else "stock"
    spec_field = field_spec(kind, spec.field)
    name = _public_name(spec.label, spec.symbol)
    subject = subject_label(spec_field) if spec_field is not None else "现价"
    if spec_field is not None and spec_field.state:
        return f"{name} {subject}为 {value_label(spec_field, spec.value)}"
    spot = is_spot_field(spec.field)
    if spec.op == "not_between":
        low = _with_unit(_num_text(spec.value), spec.unit)
        high = _with_unit(_num_text(spec.value2), spec.unit)
        left = "跌破" if spot else "低于"
        right = "涨过" if spot else "高于"
        return f"{name} {subject}{left} {low}或{right} {high}"
    if spec.op == "between":
        low = _with_unit(_num_text(spec.value), spec.unit)
        high = _with_unit(_num_text(spec.value2), spec.unit)
        return f"{name} {subject}处在 {low}到 {high} 之间"
    verbs = {"lt": "跌破", "lte": "跌到", "gt": "涨过", "gte": "涨到", "eq": "到", "ne": "不再是"}
    verb = verbs.get(spec.op, "") if spot else _OP_WORD.get(spec.op, spec.op)
    shown = _with_unit(
        value_label(spec_field, spec.value) if spec_field is not None else _num_text(spec.value),
        "" if spec_field is not None and spec_field.state else spec.unit,
    )
    return f"{name} {subject}{verb} {shown}"


def _human_watch_sentence(spec: PriceAlertSpec) -> str:
    when = "全天" if spec.off_hours else "只在交易时段"
    return (
        f"{_human_condition(spec)}时提醒你，{when}、{_every_phrase(spec.interval_sec)}看一次，"
        f"{_cool_phrase(spec.cooldown_sec)}。"
    )


def _created_message(
    spec: PriceAlertSpec,
    text: str,
    *,
    built: bool = True,
    reused: bool = False,
    reenabled: bool = False,
    task_id: int | None = None,
) -> str:
    sentence = _human_watch_sentence(spec)
    extra = ""
    if text and any(cue in text for cue in ("写一篇", "研报", "走势分析")):
        extra = "没有另写研报。"
    if reused:
        lead = f"沿用已有提醒 {task_id}" if task_id else "沿用已有提醒"
        lead += "，没有新建"
        if reenabled:
            lead += "，并重新启用"
        return f"{lead}。{sentence}{extra}"
    # built is kept so callers can tell a saved alert from a proposal; the
    # sentence itself stays the same either way.
    del built
    return f"{sentence}{extra}"


_LEGACY_CARD = re.compile(
    r"秒检查|冷却\s*\d+|当前\s*bot|不调用模型|到价工作流|监控工作流|"
    r"不是定时提示词|未命中不写提醒"
)


def humanize_stored_price_alert_card(
    summary: str,
    payload: Any = None,
    *,
    status: str = "",
) -> str:
    """已落库的旧确认卡仍是秒数和 bot id。展示时改成同一句人话。"""

    text = str(summary or "").strip()
    if not text or not _LEGACY_CARD.search(text):
        return text
    spec = _spec_from_stored_payload(payload)
    sentence = _human_watch_sentence(spec) if spec is not None else _rewrite_legacy_price_alert_card(text)
    state = str(status or "").lower()
    pending_reuse = state == "pending" and ("重新启用" in text or "不另建" in text or "复用已有" in text)
    if pending_reuse and "重新启用" not in sentence and "确认后会按这句话更新" not in sentence:
        if "重新启用" in text:
            return f"这条提醒已经有了，只是停着。确认后会重新启用：{sentence}"
        return f"这条提醒已经在了。确认后会按这句话更新：{sentence}"
    return sentence


def _spec_from_stored_payload(payload: Any) -> PriceAlertSpec | None:
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except json.JSONDecodeError:
            return None
    if not isinstance(payload, dict) or not payload:
        return None
    try:
        return _spec_from_payload(payload)
    except HTTPException:
        return None


def _legacy_condition(text: str) -> str:
    band = re.search(
        r"([\u4e00-\u9fffA-Za-z0-9.]+)\s*[（(]\s*([A-Za-z0-9.]+)\s*[）)]\s*"
        r"(现价|涨跌幅|金银比)?离开\s*([0-9.]+)\s*[–\-]\s*([0-9.]+)\s*([^（。]*)",
        text,
    )
    if band:
        name = _public_name(band.group(1), band.group(2))
        subject = band.group(3) or "现价"
        unit = (band.group(6) or "").strip()
        low = _with_unit(band.group(4), unit)
        high = _with_unit(band.group(5), unit)
        left = "跌破" if subject == "现价" else "低于"
        right = "涨过" if subject == "现价" else "高于"
        return f"{name} {subject}{left} {low}或{right} {high}"
    one = re.search(
        r"([\u4e00-\u9fffA-Za-z0-9.]+)\s*[（(]\s*([A-Za-z0-9.]+)\s*[）)]\s*"
        r"(现价|涨跌幅|金银比)(低于|高于|不高于|不低于|等于|不等于)\s*([^。]+)",
        text,
    )
    if not one:
        return ""
    name = _public_name(one.group(1), one.group(2))
    subject = one.group(3)
    op = one.group(4)
    shown = one.group(5).strip()
    verbs = {
        "低于": "跌破",
        "高于": "涨过",
        "不高于": "跌到",
        "不低于": "涨到",
        "等于": "到",
        "不等于": "不再是",
    }
    verb = verbs.get(op, op) if subject == "现价" else op
    return f"{name} {subject}{verb} {shown}"


def _rewrite_legacy_price_alert_card(text: str) -> str:
    cond = _legacy_condition(text)
    interval = re.search(r"每\s*(\d+)\s*秒", text)
    cooldown = re.search(r"冷却\s*(\d+)\s*秒", text)
    if cond and interval and cooldown:
        when = "全天" if "全天" in text else "只在交易时段"
        return (
            f"{cond}时提醒你，{when}、{_every_phrase(int(interval.group(1)))}看一次，"
            f"{_cool_phrase(int(cooldown.group(1)))}。"
        )
    cleaned = text
    if interval:
        cleaned = re.sub(
            r"每\s*\d+\s*秒检查",
            f"{_every_phrase(int(interval.group(1)))}看一次",
            cleaned,
            count=1,
        )
    if cooldown:
        cleaned = re.sub(
            r"冷却\s*\d+\s*秒",
            _cool_phrase(int(cooldown.group(1))),
            cleaned,
            count=1,
        )
    cleaned = re.sub(r"命中后直接发提醒到当前 bot（[^）]*），不调用模型。?", "", cleaned)
    cleaned = re.sub(r"当前 bot（[^）]*）", "", cleaned)
    cleaned = re.sub(r"不调用模型。?", "", cleaned)
    cleaned = re.sub(r"请确认后才会创建任务。确认前不会写入(?:工作流)?。?", "", cleaned)
    cleaned = re.sub(r"(?:将建成|已建成)(?:到价|监控)工作流，不是定时提示词：", "", cleaned)
    cleaned = re.sub(r"未命中不写提醒。", "", cleaned)
    return re.sub(r"\s+", " ", cleaned).strip()


def _condition_phrase(
    label: str,
    symbol: str,
    field: str,
    op: str,
    value: int | float | str,
    value2: int | float | None,
    unit: str,
) -> str:
    kind = "metal" if symbol in _METAL_SYMBOLS else "stock"
    spec_field = field_spec(kind, field)
    subject = subject_label(spec_field) if spec_field is not None else "现价"
    shown = value_label(spec_field, value) if spec_field is not None else _num_text(value)
    gap = f" {unit}" if unit else ""
    if op == "not_between":
        return (
            f"{label}（{symbol}）{subject}离开 {_num_text(value)}–{_num_text(value2)}{gap}"
            f"（低于 {_num_text(value)} 或高于 {_num_text(value2)}）"
        )
    if op == "between":
        return f"{label}（{symbol}）{subject}位于 {_num_text(value)}–{_num_text(value2)}{gap}"
    return f"{label}（{symbol}）{subject}{_OP_WORD.get(op, op)} {shown}{gap}"


def _prompt_text(phrase: str, field: str, *, action: str) -> str:
    if action == "notify_only":
        return f"{phrase}。命中后直接通知，不要调用模型，不要写研报。"
    if is_spot_field(field):
        return (
            f"{phrase}。"
            "只用两三句中文写清穿越方向、现价和报价时点。"
            "不要写研报，不要展开走势分析。"
        )
    return (
        f"{phrase}。"
        "只用两三句中文写清条件和当前读数。"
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
    value: int | float | str | None,
    value2: int | float | None,
) -> bool:
    if not (symbol or "").strip() or not (op or "").strip() or value is None or value == "":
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


@dataclass(frozen=True)
class _SymHit:
    start: int
    end: int
    info: tuple[str, str, str, str]
    bare: bool = False


def _symbols(text: str) -> list[tuple[str, str, str, str]]:
    """返回 (symbol, field, label, unit)，按出现顺序，同一代码只留一次。"""
    unique: list[tuple[str, str, str, str]] = []
    seen: set[str] = set()
    for hit in _symbol_hits(text):
        if hit.info[0] in seen:
            continue
        seen.add(hit.info[0])
        unique.append(hit.info)
    return unique


def _symbol_hits(text: str) -> list[_SymHit]:
    occupied: list[tuple[int, int]] = []
    hits: list[_SymHit] = []
    for match in _TICKER_RE.finditer(text):
        ticker = match.group(1).upper()
        field = "xau_usd" if ticker == "XAUUSD" else "xag_usd"
        label = "伦敦金" if ticker == "XAUUSD" else "伦敦银"
        hits.append(
            _SymHit(match.start(), match.end(), (ticker, field, label, "美元/盎司"))
        )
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
                hits.append(_SymHit(span[0], span[1], (symbol, field, label, unit)))
                occupied.append(span)
            start = index + len(alias)
    hits.extend(_security_hits(text, occupied))
    hits = _prefer_firm_symbols(text, hits)
    if not any(hit.info[0] == "XAUUSD" for hit in hits) and re.search(r"黄金|金价", text):
        thresholds = [item[1] for item in _comparisons(text)]
        if thresholds and max(thresholds) >= 1000:
            hits.append(
                _SymHit(
                    len(text),
                    len(text),
                    ("XAUUSD", "xau_usd", "伦敦金", "美元/盎司"),
                )
            )
        elif not hits:
            raise HTTPException(
                status_code=400,
                detail="请说明是伦敦金（XAUUSD）还是国内金价。任务没有创建。",
            )
    hits.sort(key=lambda hit: (hit.start, hit.end))
    return hits


def _security_hits(text: str, occupied: list[tuple[int, int]]) -> list[_SymHit]:
    number_spans = _comparison_number_spans(text)
    found: list[_SymHit] = []
    for match in _SECURITY_RE.finditer(text):
        token = match.group(1)
        end = match.end()
        if token.isdigit() and text[end : end + 1] == ".":
            continue
        if _overlaps(match.span(), occupied) or _overlaps(match.span(), number_spans):
            continue
        kind = _security_kind(token)
        if kind is None:
            continue
        if kind == "bare" and token.upper() in _reserved_tickers():
            continue
        info = _equity_tuple(token)
        if info is None:
            continue
        found.append(_SymHit(match.start(), end, info, bare=kind == "bare"))
        occupied.append(match.span())
    return found


def _security_kind(token: str) -> str | None:
    """``high`` 是交易所或带点代码；``bare`` 是可能和指标词撞车的字母代码。"""
    upper = token.strip().upper()
    if re.fullmatch(r"(?:SH|SZ|BJ|HK)\d{1,6}", upper):
        return "high"
    if re.fullmatch(r"\d{1,6}\.(?:SH|SZ|BJ|HK)", upper):
        return "high"
    if "." in upper or "-" in upper:
        return "high"
    if re.fullmatch(r"[A-Z]{3,5}", upper):
        return "bare"
    if re.fullmatch(r"\d{5,6}", upper) or re.fullmatch(r"0\d{3}", upper):
        return "high"
    return None


def _reserved_tickers() -> frozenset[str]:
    extra = {item.upper() for item in _CHANNEL_ALIASES}
    extra.update({"SH", "SZ", "BJ", "HK", "US", "CN", "XAU", "XAG", "XAUUSD", "XAGUSD"})
    return indicator_latin_tokens() | frozenset(extra)


def _equity_tuple(raw: str) -> tuple[str, str, str, str] | None:
    from templates.task_scripts._common import normalize_security

    try:
        code, market = normalize_security(raw)
    except ValueError:
        return None
    unit = _QUOTE_UNIT.get(market)
    if unit is None:
        return None
    return (code, "last", code, unit)


def _comparison_number_spans(text: str) -> list[tuple[int, int]]:
    spans: list[tuple[int, int]] = []
    for match in _CMP_RE.finditer(text):
        word = match.group(1)
        if word == "不到" and text[match.end() :].lstrip()[:1] == "点":
            continue
        if text[match.end() :].startswith("日"):
            continue
        if _parse_num(match.group(2)) is None:
            continue
        spans.append(match.span(2))
    for match in _SIDE_RE.finditer(text):
        if _parse_num(match.group(1)) is None:
            continue
        spans.append(match.span(1))
    between = _BETWEEN_RE.search(text)
    if between and _parse_num(between.group(2)) is not None:
        spans.append(between.span(2))
        spans.append(between.span(3))
    return spans


def _prefer_firm_symbols(text: str, hits: list[_SymHit]) -> list[_SymHit]:
    """有明确标的时，贴在旁边的字母串留给指标解析，不当成第二只股票。"""
    firm = [hit for hit in hits if not hit.bare]
    bare = [hit for hit in hits if hit.bare]
    if firm:
        kept = list(firm)
        for item in bare:
            if any(
                _symbols_separated(text, (item.start, item.end), (other.start, other.end))
                for other in firm
            ):
                kept.append(item)
        return kept
    if len(bare) < 2:
        return hits
    ordered = sorted(bare, key=lambda hit: hit.start)
    kept = [ordered[0]]
    for item in ordered[1:]:
        if any(
            _symbols_separated(text, (item.start, item.end), (other.start, other.end))
            for other in kept
        ):
            kept.append(item)
    return kept


def _symbols_separated(
    text: str, left: tuple[int, int], right: tuple[int, int]
) -> bool:
    first, second = (left, right) if left[0] <= right[0] else (right, left)
    return _SYMBOL_SPLIT_RE.search(text[first[1] : second[0]]) is not None


def _mask_symbol_text(text: str) -> str:
    try:
        hits = _symbol_hits(text)
    except HTTPException:
        return text
    if not hits:
        return text
    chars = list(text)
    for hit in hits:
        for index in range(hit.start, min(hit.end, len(chars))):
            chars[index] = " "
    return "".join(chars)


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
    return _equity_tuple(text)


def _comparisons(text: str) -> list[tuple[str, int | float]]:
    found: list[tuple[str, int | float]] = []
    for match in _CMP_RE.finditer(text):
        word = match.group(1)
        if word == "不到" and text[match.end() :].lstrip()[:1] == "点":
            continue
        if text[match.end() :].startswith("日"):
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
    value: int | float | str | None,
    value2: int | float | None,
) -> tuple[str, int | float | str, int | float | None] | PriceAlertDecision:
    if op:
        cleaned = op.strip().lower()
        if cleaned not in _OPS:
            return PriceAlertDecision(
                "clarify", f"不支持的比较条件 {op}。任务没有创建。"
            )
        if value is None or value == "":
            return PriceAlertDecision("clarify", "请给出阈值。任务没有创建。")
        if cleaned in _RANGE_OPS:
            if (
                type(value) not in (int, float)
                or type(value2) not in (int, float)
            ):
                return PriceAlertDecision(
                    "clarify", "区间条件需要数字上下界。任务没有创建。"
                )
            if value > value2:
                return PriceAlertDecision(
                    "clarify",
                    "区间下界不能大于上界。任务没有创建。",
                )
            return cleaned, value, value2
        return cleaned, value, None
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
