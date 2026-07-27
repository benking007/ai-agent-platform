#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""新闻预处理（隔夜要闻降幻觉）—— 时间过滤 + 主题打标 + 持仓相关度。

目标：morning_brief / closing_brief 喂给 LLM 的不再是原始 30 条 JSON，
而是结构化的、按主题归类的、明确标记"原文 vs 推断"的输入。

Public API:
    process_overnight_news(records, ref_now_iso=None, hours=14) -> dict
        过滤 + 打标 + 按持仓相关度排序，返回结构化 payload 给 prompt。
"""

from __future__ import annotations

import re
from datetime import datetime, timezone, timedelta
from typing import Any, Dict, List, Optional

BEIJING_TZ = timezone(timedelta(hours=8))

# 主题关键词字典 —— 多标签可叠加，命中一个即打标
TOPIC_KEYWORDS: Dict[str, List[str]] = {
    "gold": ["黄金", "金价", "伦敦金", "Au99", "COMEX黄金", "现货黄金", "金条", "菜百", "金店", "GLD"],
    "fed_rate": ["美联储", "降息", "加息", "利率", "Fed", "Powell", "鲍威尔", "沃什", "SLR", "联邦基金", "贴现率", "FOMC", "议息"],
    "us_stock": ["美股", "纳斯达克", "标普", "道指", "道琼斯", "SPX", "DJIA", "纳指", "NASDAQ", "S&P", "盘前", "美股盘后"],
    "hk_stock": ["港股", "恒指", "恒生", "南向", "港股通", "HSI", "国企指数"],
    "a_stock": ["A股", "上证", "沪指", "深成指", "创业板", "科创板", "北向", "陆股通"],
    "geopolitics": ["伊朗", "以色列", "俄乌", "中东", "朝鲜", "台海", "巴勒斯坦", "真主党", "胡塞",
                    "霍尔木兹", "加沙", "黎巴嫩", "也门", "导弹", "袭击", "制裁", "战事"],
    "energy": ["原油", "WTI", "布伦特", "油价", "OPEC", "天然气", "LNG", "汽油"],
    "fx": ["人民币", "美元指数", "DXY", "USDCNY", "汇率", "中间价", "外汇储备", "日元", "欧元"],
    "macro": ["非农", "CPI", "PCE", "PPI", "GDP", "PMI", "通胀", "失业率", "工业产出", "零售销售", "消费者信心"],
    "japan_korea": ["日经", "东证", "日股", "日银", "韩股", "KOSPI", "韩国央行"],
    "europe": ["欧元区", "欧央行", "ECB", "德国DAX", "法国CAC", "英镑", "英国央行", "BOE"],
    "holdings_related": [
        # 严格只用具体股票名 / 代码 / 持有的基金，避免单字关键词误命中地名/人名
        "腾讯控股", "腾讯", "00700",
        "比亚迪电子", "00285",
        "兴业银锡", "000426",
        "重庆机电", "02722",
        "广发全球精选", "天弘高端制造", "前海开源金银珠宝", "国泰海通中证500", "易方达科创50",
        # 港股观察池
        "美图公司", "美图(", "联想控股", "中国旭阳", "华虹半导体", "中芯国际",
    ],
    "holdings_industry": [
        # 持仓所在产业链（独立主题，不与 holdings_related 混淆）
        "白银", "锡价", "锡矿", "光伏", "半导体", "AI算力", "人工智能", "云计算",
        "高端制造", "新能源", "电子化学品", "存储芯片", "光通信", "金银珠宝",
    ],
}

# 主题中文标签（给 LLM 看的可读名）
TOPIC_LABELS: Dict[str, str] = {
    "gold": "🟡 黄金",
    "fed_rate": "🏛️ 美联储/利率",
    "us_stock": "🇺🇸 美股",
    "hk_stock": "🇭🇰 港股",
    "a_stock": "🇨🇳 A股",
    "geopolitics": "🌐 地缘政治",
    "energy": "⛽ 能源原油",
    "fx": "💱 外汇",
    "macro": "📊 宏观数据",
    "japan_korea": "🇯🇵🇰🇷 日韩股市",
    "europe": "🇪🇺 欧洲",
    "holdings_related": "⭐ 持仓直接相关",
    "holdings_industry": "🔗 持仓行业相关",
}


def _parse_news_time(time_str: str) -> Optional[datetime]:
    """解析东财 7×24 时间字符串 'YYYY-MM-DD HH:MM:SS' → 北京时区 datetime。"""
    if not time_str or not isinstance(time_str, str):
        return None
    try:
        dt = datetime.strptime(time_str.strip()[:19], "%Y-%m-%d %H:%M:%S")
        return dt.replace(tzinfo=BEIJING_TZ)
    except ValueError:
        return None


def filter_overnight(
    records: List[Dict[str, Any]],
    ref_now: Optional[datetime] = None,
    hours: int = 14,
) -> List[Dict[str, Any]]:
    """只保留 ref_now 之前 hours 小时内的新闻。

    默认 hours=14 是为了覆盖"昨晚 18:00 → 今早 09:00"的隔夜窗口。
    """
    if ref_now is None:
        ref_now = datetime.now(BEIJING_TZ)
    cutoff = ref_now - timedelta(hours=hours)
    out: List[Dict[str, Any]] = []
    for r in records:
        dt = _parse_news_time(r.get("time", ""))
        if dt is None:
            continue
        if dt >= cutoff:
            out.append(r)
    return out


def classify_topics(record: Dict[str, Any]) -> List[str]:
    """根据 title + summary 关键词命中，返回主题 tag 列表（可多个）。"""
    text = (record.get("title") or "") + " " + (record.get("summary") or "")
    if not text.strip():
        return []
    hits: List[str] = []
    for tag, kws in TOPIC_KEYWORDS.items():
        for kw in kws:
            if kw in text:
                hits.append(tag)
                break
    return hits


def _topic_priority_score(topics: List[str]) -> int:
    """主题优先级评分，用于相关度排序。"""
    priority_weights = {
        "holdings_related": 10,
        "gold": 8,
        "fed_rate": 7,
        "hk_stock": 7,
        "holdings_industry": 6,
        "geopolitics": 6,
        "macro": 6,
        "us_stock": 5,
        "japan_korea": 4,
        "energy": 4,
        "fx": 3,
        "europe": 2,
        "a_stock": 2,
    }
    return sum(priority_weights.get(t, 0) for t in topics)


def process_overnight_news(
    records: List[Dict[str, Any]],
    ref_now_iso: Optional[str] = None,
    hours: int = 14,
    top_k: int = 12,
) -> Dict[str, Any]:
    """完整 pipeline：过滤 + 打标 + 按相关度排序 + 顶部含主题分组。

    Returns:
        {
          "window": "...",                         # 时间窗口可读说明
          "total_before_filter": int,
          "total_after_filter": int,
          "by_topic": { "gold": [items], ... },   # 按主题聚类
          "top_items": [                          # 按相关度排序后前 K 条（喂 LLM）
            {
              "time": "2026-06-12 08:21:10",
              "title": "...",
              "summary": "...",
              "topics": ["fed_rate", "macro"],
              "topic_labels": ["🏛️ 美联储/利率", "📊 宏观数据"],
              "relevance_score": 13,
            },
          ],
          "_hint_for_llm": "..."  # 注入 prompt 的写作提示
        }
    """
    ref_now: Optional[datetime] = None
    if ref_now_iso:
        try:
            ref_now = datetime.fromisoformat(ref_now_iso)
            if ref_now.tzinfo is None:
                ref_now = ref_now.replace(tzinfo=BEIJING_TZ)
        except ValueError:
            ref_now = None

    if ref_now is None:
        ref_now = datetime.now(BEIJING_TZ)

    filtered = filter_overnight(records, ref_now=ref_now, hours=hours)

    enriched: List[Dict[str, Any]] = []
    for r in filtered:
        topics = classify_topics(r)
        if not topics:
            continue  # 完全无主题命中 → 丢弃（噪声新闻）
        enriched.append({
            "time": r.get("time"),
            "title": r.get("title"),
            "summary": (r.get("summary") or "")[:200],
            "topics": topics,
            "topic_labels": [TOPIC_LABELS.get(t, t) for t in topics],
            "relevance_score": _topic_priority_score(topics),
        })

    # 按相关度倒序 + 时间倒序
    enriched.sort(key=lambda x: (-x["relevance_score"], x["time"] or ""), reverse=False)
    enriched.sort(key=lambda x: (-x["relevance_score"], x["time"] or ""), reverse=True)
    # 实际正确排序：先 score 高的，同 score 内时间晚的
    enriched.sort(key=lambda x: (x["relevance_score"], x["time"] or ""), reverse=True)

    # 按主题分组（保留所有 enriched 条目；可能重复，因为一条多标签）
    by_topic: Dict[str, List[Dict[str, Any]]] = {}
    for it in enriched:
        for t in it["topics"]:
            by_topic.setdefault(t, []).append(it)

    top_items = enriched[:top_k]

    cutoff = ref_now - timedelta(hours=hours)
    window_str = f"{cutoff.strftime('%Y-%m-%d %H:%M')} ~ {ref_now.strftime('%Y-%m-%d %H:%M')} (近 {hours}h)"

    hint = (
        "## 隔夜要闻写作铁律（降幻觉）\n"
        "1. **每条要闻必须严格分两段**：📰 原文摘要（**逐字摘录或最低限度改写**，不加任何因果推论）"
        " ／ ⚠️ 个人推断（**明确以「个人推断：」开头**，说明这条对持仓的可能影响）\n"
        "2. **禁止外推**：如果新闻原文没有明确说「X 会导致 Y」，**不要**在原文摘要里写出因果链；"
        "可以在「个人推断」里写，但要写「个人推断」四个字\n"
        "3. **不要捏造数字**：原文没有的数字（涨跌幅、价位、估值）一律不出现；如果新闻只提了日经，"
        "**不要**自动加一句「东证 +2%」（除非数据块里另有一条新闻明确说东证）\n"
        "4. **只挑 2-3 条 relevance_score 最高的**，优先 ⭐ 持仓直接相关 / 🟡 黄金 / 🇭🇰 港股 主题\n"
        "5. 每条末尾加 `[来源: 东方财富 7×24, 时间]`\n"
        "6. 如果筛选后只有 1-2 条相关，就写 1-2 条，**不要凑数**\n"
    )

    return {
        "window": window_str,
        "total_before_filter": len(records),
        "total_after_filter": len(filtered),
        "total_with_topic": len(enriched),
        "by_topic_counts": {t: len(v) for t, v in by_topic.items()},
        "top_items": top_items,
        "_hint_for_llm": hint,
        "_source": "eastmoney 7×24 (np-weblist)",
    }


__all__ = [
    "process_overnight_news",
    "filter_overnight",
    "classify_topics",
    "TOPIC_KEYWORDS",
    "TOPIC_LABELS",
]
