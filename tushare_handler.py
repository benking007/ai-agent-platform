#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Tushare 数据源轻量桥接器。

用途：
- 将 workspace/skills/tushare-finance 作为 fin-data 的一个注册数据源纳入统一索引
- 提供统一的 handlers（dates/list/search/latest/item）
- 当前以“技能文档索引 + 按需实时查询”为主，不强依赖本地数据库落地

注意：
- 实际调用 Tushare Pro 需要环境变量 TUSHARE_TOKEN
- 依赖 tushare / pandas；未安装时会给出明确错误
"""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
from typing import Any, Optional

SKILL_DIR = Path.home() / ".openclaw" / "workspace" / "skills" / "tushare-finance"
SKILL_API_CLIENT = SKILL_DIR / "scripts" / "api_client.py"
REFERENCE_DIR = SKILL_DIR / "reference" / "接口文档"


class TushareSkillUnavailable(RuntimeError):
    pass


def _load_api_client_class():
    if not SKILL_API_CLIENT.exists():
        raise TushareSkillUnavailable(f"未找到 tushare-finance 技能脚本: {SKILL_API_CLIENT}")

    spec = importlib.util.spec_from_file_location("tushare_finance_api_client", SKILL_API_CLIENT)
    if spec is None or spec.loader is None:
        raise TushareSkillUnavailable("无法加载 tushare-finance api_client.py")

    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.TushareAPI


def _get_client():
    try:
        TushareAPI = _load_api_client_class()
        return TushareAPI()
    except Exception as e:
        raise TushareSkillUnavailable(str(e)) from e


def _read_doc_excerpt(path: Path, max_chars: int = 1200) -> str:
    try:
        text = path.read_text(encoding="utf-8")
        return text[:max_chars]
    except Exception:
        return ""


def list_tushare_docs() -> list[str]:
    if not REFERENCE_DIR.exists():
        return []
    return sorted(p.stem for p in REFERENCE_DIR.glob("*.md"))


def search_tushare_docs(keyword: str, limit: int = 50) -> list[dict[str, Any]]:
    results: list[dict[str, Any]] = []
    kw = (keyword or "").strip().lower()
    if not kw:
        return results

    for path in sorted(REFERENCE_DIR.glob("*.md")):
        name = path.stem
        excerpt = _read_doc_excerpt(path, max_chars=1500)
        hay = f"{name}\n{excerpt}".lower()
        if kw in hay:
            results.append({
                "id": name,
                "title": name,
                "type": "tushare_doc",
                "source": "tushare-finance",
                "path": str(path),
                "excerpt": excerpt[:400],
            })
        if len(results) >= limit:
            break
    return results


def get_doc_item(item_id: str) -> Optional[dict[str, Any]]:
    path = REFERENCE_DIR / f"{item_id}.md"
    if not path.exists():
        return None
    return {
        "id": item_id,
        "title": item_id,
        "type": "tushare_doc",
        "source": "tushare-finance",
        "path": str(path),
        "content": path.read_text(encoding="utf-8"),
    }


def _normalize_date(date: str) -> str:
    return date.replace("-", "") if date else date


def list_by_date(date: str) -> list[dict[str, Any]]:
    """
    默认返回一个提示型结果，告诉调用方这是技能型实时数据源，
    建议改用 search 或专门查询函数。
    """
    return [{
        "date": date,
        "source": "tushare-finance",
        "message": "tushare-finance 为实时技能型数据源。请使用 search 查询接口文档，或通过专门函数获取股票/指数/财务数据。",
    }]


def get_latest(limit: int = 20) -> list[dict[str, Any]]:
    names = list_tushare_docs()[:limit]
    return [
        {
            "id": name,
            "title": name,
            "type": "tushare_doc",
            "source": "tushare-finance",
        }
        for name in names
    ]


def get_stock_daily(ts_code: str, start_date: str, end_date: str) -> list[dict[str, Any]]:
    client = _get_client()
    df = client.get_stock_daily(ts_code, start_date, end_date)
    if hasattr(df, "to_dict"):
        return df.to_dict(orient="records")
    return []


def get_index_daily(ts_code: str, start_date: str, end_date: str) -> list[dict[str, Any]]:
    client = _get_client()
    df = client.get_index_daily(ts_code, start_date, end_date)
    if hasattr(df, "to_dict"):
        return df.to_dict(orient="records")
    return []


def get_financial_indicator(ts_code: str, start_date: str, end_date: str) -> list[dict[str, Any]]:
    client = _get_client()
    df = client.get_financial_indicator(ts_code, start_date, end_date)
    if hasattr(df, "to_dict"):
        return df.to_dict(orient="records")
    return []


def get_income_statement(ts_code: str, start_date: str, end_date: str) -> list[dict[str, Any]]:
    client = _get_client()
    df = client.get_income_statement(ts_code, start_date, end_date)
    if hasattr(df, "to_dict"):
        return df.to_dict(orient="records")
    return []


def get_stock_info(ts_code: str) -> dict[str, Any]:
    client = _get_client()
    return client.get_stock_info(ts_code)


def tushare_handlers() -> dict[str, Any]:
    return {
        "list_dates": list_tushare_docs,
        "list_by_date": list_by_date,
        "list_by_date_or_range": lambda date=None, start=None, end=None: list_by_date(date or start or ""),
        "list_premarket": lambda *args, **kwargs: [],
        "search": search_tushare_docs,
        "get_latest": get_latest,
        "get_by_id": get_doc_item,
        # 扩展专用能力
        "get_stock_daily": get_stock_daily,
        "get_index_daily": get_index_daily,
        "get_financial_indicator": get_financial_indicator,
        "get_income_statement": get_income_statement,
        "get_stock_info": get_stock_info,
    }


if __name__ == "__main__":
    print(json.dumps({
        "docs_count": len(list_tushare_docs()),
        "sample": list_tushare_docs()[:10],
    }, ensure_ascii=False, indent=2))
