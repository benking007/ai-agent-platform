# -*- coding: utf-8 -*-
"""按用户问句挑选可选的分析框架类型。

只给派发简报做文件指针（``load_analysis_guide``），不把框架正文或模块清单
写进 system，也不按必答模块验收或重写回答。成稿结构由本轮问题决定。
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence

from .asset_registry import get_asset_registry

logger = logging.getLogger(__name__)

_ANALYSIS_CUE_RE = re.compile(
    r"分析|评价|诊断|比较|对比|研究|研判|怎么看|怎么样|如何看|"
    r"还能持有|还能拿|值不值得|值不值|值得买|投资价值|"
    r"深度研报|完整报告|全面分析|走势|贵不贵|为什么涨|为什么跌|"
    r"大涨|大跌|还能买|展望|归因|配置"
)
_POINT_LOOKUP_RE = re.compile(
    r"现价|多少钱|最新价|报价多少|涨跌多少|单日涨跌|一根K|今开|昨收|"
    r"现在.{0,8}(?:多少|价格|金价|股价|净值)|"
    r"(?:金价|股价|净值|价格).{0,6}多少"
)
_AUTO_TASK_RE = re.compile(r"(?:^|\n)\s*@auto\b|任务构建者流程", re.IGNORECASE)


def select_framed_guide_type(
    request_text: str,
    symbols: Sequence[str] | None = None,
) -> str | None:
    """识别可以推荐哪一份已登记框架；点价、自动化和因子点查不推荐。

    返回值只用于可选指针。调用方不得据此预注入模块契约或要求章节覆盖。
    """

    text = str(request_text or "").strip()
    if not text or _AUTO_TASK_RE.search(text):
        return None
    try:
        from .factor_catalog import is_explicit_factor_lookup

        if is_explicit_factor_lookup(text):
            return None
    except Exception:
        logger.debug("factor lookup check skipped", exc_info=True)
    if not _ANALYSIS_CUE_RE.search(text):
        return None
    if _POINT_LOOKUP_RE.search(text) and not re.search(r"分析|诊断|研究|研判", text):
        return None

    registry = get_asset_registry()
    guide_types = set(registry.guide_types)
    ordered: list[str] = []
    for name, _start, _keyword in registry.guide_keyword_hits(text):
        if name in guide_types and name not in ordered:
            ordered.append(name)
    specific = [name for name in ordered if name != "macro"]
    if specific:
        return specific[0]
    if ordered:
        return ordered[0]
    for name in registry.resolve_types(text, symbols):
        if name in guide_types:
            return name
    return None
