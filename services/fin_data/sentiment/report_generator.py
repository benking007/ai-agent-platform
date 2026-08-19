"""
报告生成模块
使用 Jinja2 模板引擎生成 HTML 格式的情绪分析报告
"""

import logging
import os
from datetime import datetime
from typing import Any

from jinja2 import Environment, FileSystemLoader

from sentiment import config

logger = logging.getLogger(__name__)


def _as_dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _to_float(value: Any, default: float | None = None) -> float | None:
    if value is None:
        return default
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _format_weight(weight: Any) -> str:
    number = _to_float(weight, 0.0) or 0.0
    return f"{number * 100:g}%"


def _signal_color_for_level(level: str | None) -> str:
    for item in config.TRADING_ADVICE:
        if item.get("level") == level:
            return item.get("signal_color") or "#2c3e50"
    for item in config.SENTIMENT_LEVELS:
        if item.get("name") == level:
            return item.get("color") or "#2c3e50"
    return "#2c3e50"


def _normalize_advice(advice: dict | None) -> dict | None:
    """Accept model output, /analysis payload, or /advice payload."""
    if not isinstance(advice, dict):
        return None

    nested_advice = _as_dict(advice.get("advice"))
    normalized = dict(nested_advice)
    for key, value in advice.items():
        if key != "advice":
            normalized[key] = value

    factors = _as_dict(normalized.get("factors"))
    factor_scores = _as_dict(normalized.get("factor_scores"))
    if not factor_scores and factors:
        factor_scores = {
            key: factor.get("score")
            for key, factor in factors.items()
            if isinstance(factor, dict) and factor.get("score") is not None
        }

    normalized["factors"] = factors
    normalized["factor_scores"] = factor_scores
    normalized["dynamic_tips"] = normalized.get("dynamic_tips") if isinstance(normalized.get("dynamic_tips"), list) else []
    normalized["tips"] = normalized.get("tips") if isinstance(normalized.get("tips"), list) else []
    normalized["signal_color"] = normalized.get("signal_color") or _signal_color_for_level(normalized.get("level"))
    normalized["signal_icon"] = normalized.get("signal_icon") or ""
    return normalized


def _factor_items(advice: dict | None, displays: dict, composite_only: bool) -> list[dict]:
    if not advice:
        return []

    factors = _as_dict(advice.get("factors"))
    factor_scores = _as_dict(advice.get("factor_scores"))
    keys = config.FACTOR_WEIGHTS.keys() if composite_only else displays.keys()
    items = []
    for key in keys:
        factor = _as_dict(factors.get(key))
        weight = config.FACTOR_WEIGHTS.get(key, factor.get("weight", 0.0)) if composite_only else 0.0
        score = _to_float(factor_scores.get(key), None)
        if score is None:
            score = _to_float(factor.get("score"), None)
        if score is None and not factor:
            continue
        display = displays.get(key, {})
        items.append({
            "key": key,
            "name": display.get("label", key),
            "icon": display.get("icon", ""),
            "color": display.get("color", "#3498db"),
            "score": max(0.0, min(1.0, score if score is not None else 0.5)),
            "has_score": score is not None,
            "weight": weight,
            "weight_label": _format_weight(weight) if composite_only else "参考",
        })
    return items


class ReportGenerator:
    """HTML 报告生成器"""

    def __init__(self, template_dir: str = None, output_dir: str = None):
        """
        初始化报告生成器

        Args:
            template_dir: 模板目录路径
            output_dir: 输出目录路径
        """
        self.template_dir = template_dir or config.TEMPLATES_DIR
        self.output_dir = output_dir or config.DEFAULT_OUTPUT_DIR

        # 确保输出目录存在
        os.makedirs(self.output_dir, exist_ok=True)

        # 初始化 Jinja2 环境
        self.env = Environment(
            loader=FileSystemLoader(self.template_dir),
            autoescape=True,
        )

    def generate(
        self,
        analysis_data: dict,
        market_data: list = None,
        advice: dict = None,
    ) -> str:
        """
        生成 HTML 报告

        Args:
            analysis_data: 情感分析结果
            market_data: 市场行情数据（用于报告底部展示）
            advice: 多因子操作建议数据

        Returns:
            生成的报告文件路径
        """
        analysis_data = analysis_data or {}
        now = datetime.now()
        report_date = now.strftime("%Y年%m月%d日")
        report_datetime = now.strftime("%Y-%m-%d %H:%M:%S")

        advice = _normalize_advice(advice)
        factor_items = _factor_items(advice, config.FACTOR_DISPLAY, composite_only=True)
        reference_factor_items = _factor_items(advice, config.REFERENCE_FACTOR_DISPLAY, composite_only=False)

        # 构建模板上下文
        context = {
            "report_date": report_date,
            "report_datetime": report_datetime,
            # 操作建议（多因子）
            "advice": advice,
            "factor_items": factor_items,
            "reference_factor_items": reference_factor_items,
            "factor_weights": config.FACTOR_WEIGHTS,
            # 核心数据
            "distribution": analysis_data.get("distribution", {}),
            "keywords": analysis_data.get("keywords", []),
            "trend": analysis_data.get("trend", []),
            "level": analysis_data.get("level", {}),
            "typical_posts": analysis_data.get("typical_posts", {}),
            "key_events": analysis_data.get("key_events", []),
            # 市场行情
            "market_data": market_data,
            # 配置参数
            "sentiment_levels": config.SENTIMENT_LEVELS,
            "positive_threshold": config.POSITIVE_THRESHOLD,
            "negative_threshold": config.NEGATIVE_THRESHOLD,
        }

        # 渲染模板
        try:
            template = self.env.get_template("report.html")
            html_content = template.render(**context)
        except Exception as e:
            logger.error(f"模板渲染失败: {e}")
            raise

        # 生成文件名
        timestamp = now.strftime("%Y%m%d_%H%M%S")
        filename = f"{config.REPORT_FILENAME_PREFIX}_{timestamp}.html"
        filepath = os.path.join(self.output_dir, filename)

        # 写入文件
        with open(filepath, "w", encoding="utf-8") as f:
            f.write(html_content)

        logger.info(f"报告已生成: {filepath}")
        return filepath
