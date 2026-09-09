"""Pure free-text screening intent and template fingerprint matching.

This module performs no I/O.  It deliberately separates broad screening intent
from the narrower template fingerprint so a generic selection request can fail
closed instead of being guessed into a deterministic ScreenSpec.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, Literal


@dataclass(frozen=True)
class ScreenTemplateFingerprint:
    template_id: str
    title: str
    execution_kind: str
    subject_type: Literal["asset", "sector"]
    deterministic_supported: bool
    patterns: tuple[re.Pattern[str], ...]


@dataclass(frozen=True)
class FreeTextScreenMatch:
    status: Literal["matched", "unmatched", "ambiguous", "unsupported"]
    reason_code: str
    intent_evidence: tuple[str, ...]
    template_evidence: tuple[str, ...] = ()
    template_id: str | None = None
    title: str | None = None
    execution_kind: str = "screen_only"
    subject_type: Literal["asset", "sector"] = "asset"
    matched_template_ids: tuple[str, ...] = ()
    notice: str | None = None

    @property
    def executable(self) -> bool:
        return self.status == "matched" and self.template_id is not None


def _patterns(*values: str) -> tuple[re.Pattern[str], ...]:
    return tuple(re.compile(value, re.IGNORECASE) for value in values)


# Fingerprints are intentionally high-signal phrases from the 15 production
# template names/prompts.  A match is accepted only when exactly one template
# matches; overlap is an auditable terminal rather than an arbitrary tie-break.
SCREEN_TEMPLATE_FINGERPRINTS: tuple[ScreenTemplateFingerprint, ...] = (
    ScreenTemplateFingerprint(
        "breakout_20d",
        "20 日平台突破",
        "screen_only",
        "asset",
        True,
        _patterns(
            r"平台.{0,4}突破",
            r"(?:20|二十)\s*日.{0,5}(?:新高|突破)",
            r"放量.{0,4}突破",
        ),
    ),
    ScreenTemplateFingerprint(
        "multi_ma_bullish",
        "均线多头",
        "screen_only",
        "asset",
        True,
        _patterns(
            r"均线.{0,4}(?:多头|开花)",
            r"多头.{0,3}排列",
            r"MA\s*5.{0,12}MA\s*10.{0,12}MA\s*20.{0,12}MA\s*60",
        ),
    ),
    ScreenTemplateFingerprint(
        "growth_accelerator",
        "成长加速",
        "screen_only",
        "asset",
        True,
        _patterns(
            r"成长.{0,3}加速",
            r"净利(?:润)?增速.{0,8}(?:提升|加速)",
            r"营收(?:增速)?.{0,8}加速",
            r"利润(?:增速)?.{0,8}加速",
        ),
    ),
    ScreenTemplateFingerprint(
        "hist_valuation_cheap",
        "历史低估值",
        "screen_only",
        "asset",
        False,
        _patterns(
            r"历史.{0,5}低分位",
            r"低估值",
            r"(?:PE|市盈率).{0,10}分位",
        ),
    ),
    ScreenTemplateFingerprint(
        "cash_cow_real",
        "现金奶牛",
        "screen_only",
        "asset",
        False,
        _patterns(
            r"现金奶牛",
            r"经营现金流.{0,16}(?:净利|净利润)",
        ),
    ),
    ScreenTemplateFingerprint(
        "ma_quarter_break",
        "季度线突破",
        "screen_then_analyze",
        "asset",
        False,
        _patterns(
            r"(?:季度线|季线).{0,6}(?:突破|上穿)",
            r"(?:突破|上穿).{0,6}(?:季度线|季线)",
            r"(?:MA\s*250|250\s*日均线).{0,6}(?:突破|上穿)",
            r"放量.{0,5}(?:突破|上穿).{0,5}年线",
        ),
    ),
    ScreenTemplateFingerprint(
        "weekly_turn_corner",
        "周线拐点",
        "screen_then_analyze",
        "asset",
        False,
        _patterns(
            r"周线.{0,5}拐点",
            r"周线.{0,10}MACD",
            r"周线.{0,10}MA\s*20",
        ),
    ),
    ScreenTemplateFingerprint(
        "ten_day_slash",
        "十日急跌超卖",
        "screen_then_analyze",
        "asset",
        False,
        _patterns(
            r"(?:10|十)\s*日.{0,8}(?:大跌|跌幅).{0,12}(?:15\s*%|RSI)",
            r"RSI.{0,8}(?:30|三十).{0,12}(?:10|十)\s*日",
        ),
    ),
    ScreenTemplateFingerprint(
        "big_money_flow",
        "大资金流入",
        "screen_then_analyze",
        "sector",
        False,
        _patterns(
            r"大资金.{0,5}流入",
            r"成交额.{0,10}(?:2\s*倍|200\s*%).{0,12}(?:5\s*亿|亿元)",
            r"行业.{0,8}资金流入",
        ),
    ),
    ScreenTemplateFingerprint(
        "sudden_heavy_volume",
        "突然放巨量",
        "screen_then_analyze",
        "sector",
        False,
        _patterns(
            r"突然.{0,3}(?:放量|放巨量)",
            r"巨量.{0,4}异动",
            r"量比.{0,8}2(?:\.5)?.{0,12}换手",
        ),
    ),
    ScreenTemplateFingerprint(
        "continuous_climbing",
        "连续爬升/下行",
        "screen_then_aggregate",
        "sector",
        False,
        _patterns(
            r"连续.{0,3}(?:爬升|下行)",
            r"连(?:涨|跌).{0,6}(?:4|四)\s*天",
        ),
    ),
    ScreenTemplateFingerprint(
        "market_breadth",
        "市场宽度",
        "market_aggregate",
        "asset",
        False,
        _patterns(
            r"市场.{0,3}宽度",
            r"涨跌.{0,3}家数",
            r"上涨家数.{0,12}下跌家数",
        ),
    ),
    ScreenTemplateFingerprint(
        "high_low_alert",
        "新高新低提醒",
        "portfolio_diagnosis",
        "asset",
        False,
        _patterns(
            r"新高.{0,4}新低",
            r"(?:60|六十)\s*日.{0,4}(?:新高|新低)",
        ),
    ),
    ScreenTemplateFingerprint(
        "sector_traffic_light",
        "板块红绿灯",
        "portfolio_diagnosis",
        "sector",
        False,
        _patterns(
            r"(?:板块|行业).{0,3}红绿灯",
            r"行业集中度.{0,10}(?:红|黄|绿)",
        ),
    ),
    ScreenTemplateFingerprint(
        "ma_flat_lie",
        "均线平躺",
        "single_asset_research",
        "asset",
        False,
        _patterns(
            r"均线.{0,3}(?:平躺|走平)",
            r"年线.{0,3}(?:平躺|走平)",
        ),
    ),
)


_SCREEN_ACTION_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    (
        "scan",
        re.compile(
            r"扫描.{0,16}(?:全市场|A股|市场|自选池|股票池|股票|个股|标的|周线|板块)",
            re.IGNORECASE,
        ),
    ),
    ("filter", re.compile(r"筛选", re.IGNORECASE)),
    (
        "select_out",
        re.compile(
            r"(?:选出|挑出|找出).{0,16}(?:股票|个股|标的|公司|候选|行业|板块)"
            r"|(?:股票|个股|标的|公司|候选|行业|板块).{0,16}(?:选出|挑出|找出)",
            re.IGNORECASE,
        ),
    ),
    ("stock_selection", re.compile(r"(?<!自)选股", re.IGNORECASE)),
)
_SCREEN_SCOPE_CONDITION_RE = re.compile(
    r"(?:全市场|自选池|自选股池|股票池|候选池).{0,20}"
    r"(?:符合|满足|条件|突破|均线|成长|估值|现金流|放量|RSI|新高|周线|板块|连续)"
    r"|(?:符合|满足|条件|突破|均线|成长|估值|现金流|放量|RSI|新高|周线|板块|连续)"
    r".{0,20}(?:全市场|自选池|自选股池|股票池|候选池)",
    re.IGNORECASE,
)
_MA_QUARTER_SCOPE_RE = re.compile(
    r"季度线|季线|MA\s*250|250\s*日均线|年线", re.IGNORECASE
)


def match_free_text_screen(message: str) -> FreeTextScreenMatch | None:
    """Return one precise template match or a typed fail-closed result."""

    text = " ".join(str(message or "").split())
    if not text:
        return None
    intent_evidence = tuple(
        f"screen_intent:{code}"
        for code, pattern in _SCREEN_ACTION_PATTERNS
        if pattern.search(text)
    )
    if _SCREEN_SCOPE_CONDITION_RE.search(text):
        intent_evidence = (*intent_evidence, "screen_intent:scoped_conditions")
    intent_evidence = tuple(dict.fromkeys(intent_evidence))
    if not intent_evidence:
        return None

    matched: list[tuple[ScreenTemplateFingerprint, tuple[str, ...]]] = []
    for fingerprint in SCREEN_TEMPLATE_FINGERPRINTS:
        evidence = tuple(
            f"template_fingerprint:{fingerprint.template_id}:{index}"
            for index, pattern in enumerate(fingerprint.patterns, 1)
            if pattern.search(text)
        )
        if evidence:
            matched.append((fingerprint, evidence))

    # “放量突破” belongs to breakout_20d, while an explicit quarterly/year-line
    # object is the more specific ma_quarter_break template.  Resolve that one
    # documented overlap before applying the otherwise strict ambiguity gate.
    matched_ids = {item[0].template_id for item in matched}
    if {"breakout_20d", "ma_quarter_break"}.issubset(
        matched_ids
    ) and _MA_QUARTER_SCOPE_RE.search(text):
        matched = [item for item in matched if item[0].template_id != "breakout_20d"]

    if not matched:
        notice = (
            "无法匹配确定性筛选模板，按逐只研究处理会较慢且可能不完整；"
            "本轮已停止自动降级，请补充模板名称或更明确的筛选语义。"
        )
        return FreeTextScreenMatch(
            status="unmatched",
            reason_code="screen_template_unmatched",
            intent_evidence=intent_evidence,
            notice=notice,
        )

    if len(matched) > 1:
        template_ids = tuple(item[0].template_id for item in matched)
        notice = (
            "筛选语义同时匹配多个确定性模板（"
            + "、".join(template_ids)
            + "），为避免误筛，本轮未执行且未回落为逐只研究。"
        )
        return FreeTextScreenMatch(
            status="ambiguous",
            reason_code="screen_template_ambiguous",
            intent_evidence=intent_evidence,
            template_evidence=tuple(
                code for _fingerprint, codes in matched for code in codes
            ),
            matched_template_ids=template_ids,
            notice=notice,
        )

    fingerprint, evidence = matched[0]
    if not fingerprint.deterministic_supported:
        if fingerprint.template_id in {"cash_cow_real", "hist_valuation_cheap"}:
            notice = (
                f"已匹配确定性筛选模板「{fingerprint.title}」"
                f"（{fingerprint.template_id}），但该筛选模板数据未齐，"
                "暂不支持确定性执行；本轮未回落为逐只研究。"
            )
            reason_code = "screen_template_c2_unsupported"
        else:
            notice = (
                f"已匹配筛选模板「{fingerprint.title}」"
                f"（{fingerprint.template_id}），但其确定性声明或所需执行能力"
                "尚未齐备，暂不支持确定性执行；本轮未回落为逐只研究。"
            )
            reason_code = "screen_template_not_deterministic"
        return FreeTextScreenMatch(
            status="unsupported",
            reason_code=reason_code,
            intent_evidence=intent_evidence,
            template_evidence=evidence,
            template_id=fingerprint.template_id,
            title=fingerprint.title,
            execution_kind=fingerprint.execution_kind,
            subject_type=fingerprint.subject_type,
            matched_template_ids=(fingerprint.template_id,),
            notice=notice,
        )

    return FreeTextScreenMatch(
        status="matched",
        reason_code="free_text_screen_template_matched",
        intent_evidence=intent_evidence,
        template_evidence=evidence,
        template_id=fingerprint.template_id,
        title=fingerprint.title,
        execution_kind=fingerprint.execution_kind,
        subject_type=fingerprint.subject_type,
        matched_template_ids=(fingerprint.template_id,),
    )


def build_free_text_screen_routing_decision(
    match: FreeTextScreenMatch,
    declaration: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Serialize a match into the existing chat RoutingDecisionV1 envelope."""

    decision: dict[str, Any] = {
        "schema_version": 1,
        "intent": "screen",
        "primary_reason_code": match.reason_code,
        "evidence_codes": list(
            dict.fromkeys((*match.intent_evidence, *match.template_evidence))
        ),
        "reason_codes": [match.reason_code],
        "execution_kind": match.execution_kind,
        "subject_type": match.subject_type,
        "subject_scope": "group" if match.subject_type == "sector" else "candidate_ref",
        "analysis_topk": 10,
        "requested_analysis_topk": 10,
        "snapshot_action": "rescreen",
        "routing_source": "free_text_template_fingerprint",
        "routing_status": "ready" if match.executable else "rejected",
    }
    if match.template_id:
        decision["task_type"] = match.template_id
        decision["template_id"] = match.template_id
    if match.matched_template_ids:
        decision["matched_template_ids"] = list(match.matched_template_ids)

    if match.executable:
        source = dict(declaration or {})
        if source.get("universe") is not None and source.get("conditions") is not None:
            decision["screen_request"] = copy.deepcopy(
                {
                    key: source[key]
                    for key in ("universe", "conditions", "sort", "limit")
                    if source.get(key) is not None
                }
            )
            return decision
        decision.update(
            {
                "primary_reason_code": "screen_template_declaration_missing",
                "reason_codes": ["screen_template_declaration_missing"],
                "routing_status": "rejected",
            }
        )
        match_notice = (
            f"已匹配确定性筛选模板「{match.title or match.template_id}」，"
            "但模板结构化声明缺失，暂不支持确定性执行；"
            "本轮未回落为逐只研究。"
        )
        decision["terminal"] = {
            "code": "screen_template_declaration_missing",
            "reason": "screen_template_declaration_missing",
            "message": match_notice,
        }
        return decision

    decision["terminal"] = {
        "code": match.reason_code,
        "reason": match.reason_code,
        "message": match.notice or "筛选请求无法确定性执行；本轮未回落为逐只研究。",
    }
    return decision


__all__ = [
    "SCREEN_TEMPLATE_FINGERPRINTS",
    "FreeTextScreenMatch",
    "ScreenTemplateFingerprint",
    "build_free_text_screen_routing_decision",
    "match_free_text_screen",
]
