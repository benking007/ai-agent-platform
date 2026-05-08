# -*- coding: utf-8 -*-
"""
策略层：基于 fin-data 多数据源组合生成观察池/信号列表，不构成投资建议。

可用策略：
- org_consensus: 机构共识（机构净买入前 N）
- popular_org: 人气+资金共振（人气 top 与机构净买交集）
- topic_leaders: 题材龙头（优品题材按成分股数取龙头）
- emo_strength: 情绪强度（涨停池 + 异动解读交集）
"""

from .strategies import (
    run_org_consensus,
    run_popular_org,
    run_topic_leaders,
    run_emo_strength,
    run_flash_driven,
    run_industry_leader_consensus,
    list_strategies,
)

__all__ = [
    "run_org_consensus",
    "run_popular_org",
    "run_topic_leaders",
    "run_emo_strength",
    "run_flash_driven",
    "run_industry_leader_consensus",
    "list_strategies",
]
