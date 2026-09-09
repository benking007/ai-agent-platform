#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自然语言 → 海通条件方言 翻译层（NL→HTSC dialect）。

词典蓝本: services/fin_data/docs/htsc-conditions-nl-map.md
职责边界:
- 强等价预设匹配(resolve_q_to_strategy,condition_keywords.json 关键词/正则子串)
  由 realtime_conditions 先行,命中即走预设(含带参提取);
- 本层只处理「预设未命中」的自然语言,三态返回:
    1. (dialect_text, None)    方言改写成功 → 用方言短句调海通
    2. (None, note)            明确不支持   → 拒绝透传,note 为原因(供用户/agent 理解)
    3. (None, None)            原样兜底     → 交海通自然语言解析(仅适合简单句)

实测依据(2026-09-09 直调 mall.95579/pcmall/condition/1400006.do):
- 原样复杂长句透传: 0 条命中
- 方言短句: 「均线股价上穿250日线」→3 条;「股价突破250日线 量比大于1.3」→50 条;
  「成交额放大」→50 条;「低市净率低市盈率」→50 条
"""

from __future__ import annotations

import re
from typing import Optional, Tuple

# ---- 250日线/年线语义 → 海通方言（海通能解析 250日线 的突破/超过） ----
_MA250_HINT = re.compile(r"年线|250日线|250日均线|MA250")
_MA250_BREAK_ACT = re.compile(r"突破|上穿|站上|升破|收复|冲破|翻越|上冲|首次|刚刚")
_VOL_TIMES = re.compile(r"([\d.]+)\s*倍")

# ---- 成交额/放量 → 「成交额放大」（实测 50 条） ----
_AMOUNT_HINT = re.compile(r"成交额|成交金额")
_AMOUNT_ACT = re.compile(r"放大|放量|大于|超过|倍|亿元")

# ---- 低估值口语/分位低 → 「低市净率低市盈率」（实测 50 条；分位语义按降级处理） ----
_LOWVAL_DIRECT = re.compile(r"低市盈率|低市净率|低估值|估值低")
_LOWVAL_PCT = re.compile(r"(?:市盈率|PE|市净率|PB).{0,16}(?:分位|百分位)")

# ---- 明确不支持（海通无对应概念） ----
_STAGNANT = re.compile(r"滞涨|滞胀|放量滞涨|-2%|−2%")
_E_AMPLITUDE = re.compile(r"振幅|乖离")
_E_PCTILE = re.compile(r"分位|百分位")
_E_LISTING = re.compile(r"次新股?|上市(?:不足|超过|满|时间)?")


def _ma250_dialect(qn: str) -> Optional[str]:
    """年线/250日线 突破或站上 → 方言；带量能倍数时拼接量比。"""
    if not _MA250_HINT.search(qn):
        return None
    if _MA250_BREAK_ACT.search(qn):
        parts = ["股价突破250日线"]
    else:
        parts = ["均线股价超过250日线"]
    m = _VOL_TIMES.search(qn)
    if m:
        parts.append(f"量比大于{m.group(1)}")
    return " ".join(parts)


def _amount_dialect(qn: str) -> Optional[str]:
    """成交额放大/放量(无滞涨语境) → 「成交额放大」。"""
    if not _AMOUNT_HINT.search(qn) or not _AMOUNT_ACT.search(qn):
        return None
    return "成交额放大"


def _lowval_dialect(qn: str) -> Optional[str]:
    """低市盈率/低市净率/估值分位低 → 「低市净率低市盈率」(降级:丢分位限定)。"""
    if _LOWVAL_DIRECT.search(qn) or _LOWVAL_PCT.search(qn):
        return "低市净率低市盈率"
    return None


def _unsupported_reason(qn: str) -> Optional[str]:
    """方言全部未命中时的拒绝原因；无原因返回 None(走原样兜底)。"""
    reasons: list[str] = []
    if _STAGNANT.search(qn):
        reasons.append("放量滞涨(当日涨幅收窄)海通无对应条件,可改查「放量」或「涨跌幅连续N天」")
    if _E_AMPLITUDE.search(qn):
        reasons.append("振幅/乖离率海通无此条件")
    if _E_PCTILE.search(qn) and not (_LOWVAL_DIRECT.search(qn) or _LOWVAL_PCT.search(qn)):
        reasons.append("历史分位条件海通无此概念")
    if _E_LISTING.search(qn):
        reasons.append("上市年限/次新过滤海通无此条件")
    return "；".join(reasons) or None


def translate_dialect(qn: str) -> Tuple[Optional[str], Optional[str]]:
    """方言改写层入口。返回 (dialect_text|None, unsupported_note|None)。"""
    for builder in (_ma250_dialect, _amount_dialect, _lowval_dialect):
        text = builder(qn)
        if text:
            return text, None
    return None, _unsupported_reason(qn)
