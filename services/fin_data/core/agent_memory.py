#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Agent 长程记忆模块
记录关键决策、配置变更、技术债务，支持跨会话恢复上下文。
"""

import json
import logging
import os
import time
from datetime import datetime
from typing import Optional

logger = logging.getLogger("agent_memory")

# ========== 配置 ==========

MEMORY_DB_PATH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "data", "agent_memory.json")
MAX_SNAPSHOTS = 20  # 最多保留的快照数


# ========== 数据结构 ==========

class DecisionRecord:
    """一个关键决策的记录"""

    def __init__(
        self,
        topic: str,
        decision: str,
        reason: str,
        alternatives: list = None,
        files_changed: list = None,
        tags: list = None,
    ):
        self.topic = topic
        self.decision = decision
        self.reason = reason
        self.alternatives = alternatives or []
        self.files_changed = files_changed or []
        self.tags = tags or []
        self.timestamp = datetime.now().isoformat()

    def to_dict(self):
        return {
            "topic": self.topic,
            "decision": self.decision,
            "reason": self.reason,
            "alternatives": self.alternatives,
            "files_changed": self.files_changed,
            "tags": self.tags,
            "timestamp": self.timestamp,
        }


class ConfigSnapshot:
    """配置/权重的快照"""

    def __init__(self, label: str, config_data: dict, files: list = None):
        self.label = label
        self.config_data = config_data
        self.files = files or []
        self.timestamp = datetime.now().isoformat()

    def to_dict(self):
        return {
            "label": self.label,
            "config_data": self.config_data,
            "files": self.files,
            "timestamp": self.timestamp,
        }


# ========== 记忆管理器 ==========

class AgentMemory:
    """Agent 长程记忆管理器"""

    def __init__(self, db_path: str = MEMORY_DB_PATH):
        self.db_path = db_path
        self._data = self._load()

    def _load(self) -> dict:
        """加载记忆存储"""
        if os.path.exists(self.db_path):
            try:
                with open(self.db_path, "r", encoding="utf-8") as f:
                    return json.load(f)
            except (json.JSONDecodeError, OSError):
                logger.warning(f"记忆文件损坏，重新初始化: {self.db_path}")

        return {
            "project": "fin-data",
            "created_at": datetime.now().isoformat(),
            "updated_at": datetime.now().isoformat(),
            "decisions": [],        # 关键决策列表
            "snapshots": [],        # 配置快照
            "todo": [],             # 待办事项
            "technical_debt": [],   # 技术债务
            "user_preferences": {}, # 用户偏好
            "version": 1,
        }

    def _save(self):
        """持久化记忆"""
        os.makedirs(os.path.dirname(self.db_path), exist_ok=True)
        self._data["updated_at"] = datetime.now().isoformat()
        with open(self.db_path, "w", encoding="utf-8") as f:
            json.dump(self._data, f, ensure_ascii=False, indent=2)

    # ==================== 决策管理 ====================

    def record_decision(
        self,
        topic: str,
        decision: str,
        reason: str,
        alternatives: list = None,
        files_changed: list = None,
        tags: list = None,
    ) -> dict:
        """
        记录一个关键决策

        Args:
            topic: 决策主题，如 "社区数据源选择"
            decision: 决策内容，如 "改用东方财富股吧代替雪球热帖"
            reason: 决策理由
            alternatives: 被否定的替代方案
            files_changed: 涉及改动的文件
            tags: 标签，如 ["data_source", "scraper"]
        """
        record = DecisionRecord(
            topic=topic,
            decision=decision,
            reason=reason,
            alternatives=alternatives,
            files_changed=files_changed,
            tags=tags,
        )

        self._data["decisions"].append(record.to_dict())
        self._save()

        logger.info(f"📝 决策记录: [{topic}] {decision[:60]}...")
        return record.to_dict()

    def get_decisions(self, topic: str = None, tag: str = None, limit: int = 10) -> list:
        """检索决策记录"""
        decisions = self._data.get("decisions", [])

        if topic:
            decisions = [d for d in decisions if topic.lower() in d["topic"].lower()]
        if tag:
            decisions = [d for d in decisions if tag in d.get("tags", [])]

        return decisions[-limit:]

    def get_latest_decisions(self, count: int = 5) -> list:
        """获取最近N条决策"""
        return self._data.get("decisions", [])[-count:]

    # ==================== 快照管理 ====================

    def snapshot(
        self,
        label: str,
        config_data: dict,
        files: list = None,
    ) -> dict:
        """
        保存配置快照

        Args:
            label: 快照名称，如 "v1-雪球权重40%"
            config_data: 配置数据
            files: 相关文件列表
        """
        snap = ConfigSnapshot(label=label, config_data=config_data, files=files)
        snaps = self._data["snapshots"]
        snaps.append(snap.to_dict())

        # 限制快照数量
        if len(snaps) > MAX_SNAPSHOTS:
            self._data["snapshots"] = snaps[-MAX_SNAPSHOTS:]

        self._save()
        logger.info(f"📸 配置快照: [{label}]")
        return snap.to_dict()

    def get_snapshot(self, label: str = None) -> Optional[dict]:
        """获取快照"""
        snaps = self._data.get("snapshots", [])
        if label:
            for s in reversed(snaps):
                if label in s.get("label", ""):
                    return s
            return None
        return snaps[-1] if snaps else None

    # ==================== 待办/技术债务 ====================

    def add_todo(self, item: str, priority: str = "medium", tags: list = None):
        """添加待办"""
        entry = {
            "item": item,
            "priority": priority,
            "tags": tags or [],
            "created_at": datetime.now().isoformat(),
            "done": False,
        }
        self._data["todo"].append(entry)
        self._save()
        logger.info(f"📋 待办: [{priority}] {item}")

    def add_technical_debt(self, item: str, impact: str = "medium", fix_suggestion: str = ""):
        """记录技术债务"""
        entry = {
            "item": item,
            "impact": impact,
            "fix_suggestion": fix_suggestion,
            "created_at": datetime.now().isoformat(),
        }
        self._data["technical_debt"].append(entry)
        self._save()
        logger.info(f"🔧 技术债务: [{impact}] {item}")

    def get_todos(self, done: bool = False) -> list:
        """获取待办"""
        return [t for t in self._data.get("todo", []) if t.get("done") == done]

    # ==================== 用户偏好 ====================

    def set_preference(self, key: str, value):
        """记录用户偏好"""
        self._data["user_preferences"][key] = {
            "value": value,
            "updated_at": datetime.now().isoformat(),
        }
        self._save()

    def get_preference(self, key: str, default=None):
        """获取用户偏好"""
        pref = self._data["user_preferences"].get(key)
        return pref["value"] if pref else default

    # ==================== 上下文构建 ====================

    def build_context(self, topics: list = None, max_decisions: int = 5) -> str:
        """
        构建可注入 Prompt 的上下文摘要

        Returns:
            格式化的上下文文本
        """
        parts = []

        # 用户偏好
        prefs = self._data.get("user_preferences", {})
        if prefs:
            pref_lines = []
            for k, v in prefs.items():
                pref_lines.append(f"  - {k}: {v['value']}")
            parts.append("【用户偏好】\n" + "\n".join(pref_lines))

        # 关键决策
        decisions = self.get_decisions(limit=max_decisions)
        if topics:
            filtered = []
            for d in decisions:
                if any(t.lower() in d["topic"].lower() for t in topics):
                    filtered.append(d)
            decisions = filtered if filtered else decisions[-3:]

        if decisions:
            dec_lines = []
            for d in decisions:
                files = d.get("files_changed", [])
                file_info = f" [{', '.join(files[:3])}]" if files else ""
                dec_lines.append(
                    f"  - [{d['topic']}] {d['decision']}（理由：{d['reason'][:60]}）{file_info}"
                )
            parts.append("【历史关键决策】\n" + "\n".join(dec_lines))

        # 待办
        todos = self.get_todos(done=False)
        if todos:
            todo_lines = [f"  - [{t['priority']}] {t['item']}" for t in todos[:3]]
            parts.append("【待办事项】\n" + "\n".join(todo_lines))

        # 技术债务
        debts = self._data.get("technical_debt", [])
        if debts:
            debt_lines = [f"  - [{d['impact']}] {d['item']}" for d in debts[-2:]]
            parts.append("【技术债务】\n" + "\n".join(debt_lines))

        return "\n\n".join(parts)

    def build_prompt_suffix(self, max_decisions: int = 5) -> str:
        """
        生成可直接追加到系统 Prompt 的记忆后缀
        """
        context = self.build_context(max_decisions=max_decisions)
        if not context:
            return ""

        return f"""
【会话记忆参考】
{context}
"""


# ========== 快速集成示例 ==========

def demo():
    """演示记忆系统的使用"""
    mem = AgentMemory()

    # 记录之前的决策
    mem.record_decision(
        topic="社区数据源选型",
        decision="彻底移除雪球依赖与 mock 降级；社区文本仅用东方财富股吧/基金吧+同花顺快讯",
        reason="雪球接口长期不可用且会降级到虚假 mock，污染五因子评分",
        alternatives=[
            "继续保留雪球但降权（已被否决）",
            "雪球失败时用 mock（已被否决）",
        ],
        files_changed=[
            "crawl_sentiment.py", "crawl_guba.py", "multi_factor.py",
            "sentiment/config.py", "sentiment/scraper.py(deleted)",
            "sentiment_routes.py", "page_dashboard.js",
        ],
        tags=["data_source", "scraper", "guba", "no_mock"],
    )

    # 记录权重调整
    mem.record_decision(
        topic="因子权重分配",
        decision="股吧40% + 基金吧25% + 同花顺快讯35%（可用源归一化）；无源时中性0.5",
        reason="移除雪球后按原实时源比例重分配，禁止 mock 填充",
        files_changed=["multi_factor.py", "sentiment/config.py"],
        tags=["weight", "config"],
    )

    # 记录配置快照
    mem.snapshot(
        label="v3-去雪球去mock_20260720",
        config_data={
            "factor_weights": {
                "text_sentiment": 0.25,
                "fund_flow": 0.20,
                "market_breadth": 0.25,
                "technical": 0.15,
                "emotion_strength": 0.15,
            },
            "text_source_weights": {
                "guba_stock": 0.40,
                "guba_fund": 0.25,
                "flash": 0.35,
            },
            "guba_indices": ["zssh000001", "zssz399001", "zssz399006", "zsgjhsi"],
            "xueqiu_removed": True,
            "mock_removed": True,
        },
        files=["multi_factor.py", "config.py", "crawl_sentiment.py"],
    )

    # 记录待办
    mem.add_todo("添加恒生指数吧的节假日判断逻辑", priority="low", tags=["bug"])

    # 用户偏好
    mem.set_preference("数据质量要求", "高 - 偏好实时数据而非精选数据")
    mem.set_preference("详细程度", "中等 - 需要解释但不需要逐行注释")

    # 生成上下文
    print("=" * 60)
    print("🔍 Agent 记忆上下文")
    print("=" * 60)
    print(mem.build_context())
    print()
    print(mem.build_prompt_suffix())


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
    demo()
