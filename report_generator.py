"""
报告生成模块
使用 Jinja2 模板引擎生成 HTML 格式的情绪分析报告
"""

import logging
import os
from datetime import datetime

from jinja2 import Environment, FileSystemLoader

import config

logger = logging.getLogger(__name__)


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
        is_mock: bool = False,
    ) -> str:
        """
        生成 HTML 报告

        Args:
            analysis_data: 情感分析结果
                - distribution: 情感分布
                - keywords: 关键词列表
                - trend: 情绪趋势
                - level: 情绪等级
                - typical_posts: 典型案例
                - key_events: 关键事件
            market_data: 市场行情数据
            is_mock: 是否为模拟数据

        Returns:
            生成的报告文件路径
        """
        now = datetime.now()
        report_date = now.strftime("%Y年%m月%d日")
        report_datetime = now.strftime("%Y-%m-%d %H:%M:%S")

        # 构建模板上下文
        context = {
            "report_date": report_date,
            "report_datetime": report_datetime,
            "is_mock": is_mock,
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
