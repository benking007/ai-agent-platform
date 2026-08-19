#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
Tushare 数据源轻量桥接器。

用途：
- 将 workspace/skills/tushare-finance 作为 fin-data 的一个注册数据源纳入统一索引
- 提供统一的 handlers（dates/list/search/latest/item）
- 当前以"技能文档索引 + 按需实时查询"为主，不强依赖本地数据库落地

两条调用链路（按优先级）：
  1. 外部 skill：~/.openclaw/workspace/skills/tushare-finance/scripts/api_client.py
  2. 直连回退：pip 安装的 tushare 包 + TUSHARE_TOKEN 环境变量

任一条可用即能工作；两条都不可用时抛 TushareSkillUnavailable。
"""

from __future__ import annotations

import importlib.util
import json
import os
from pathlib import Path
from typing import Any, Optional

SKILL_DIR = Path.home() / ".config" / "opencode" / "skills" / "tushare-finance"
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


class _DirectTushareAPI:
    """不依赖外部 skill 目录的回退实现，直接用 pip 安装的 tushare 包。"""

    def __init__(self) -> None:
        token = (os.environ.get("TUSHARE_TOKEN") or "").strip()
        if not token:
            # 最后尝试从 .env 读一次（独立脚本场景）
            env_path = Path(__file__).resolve().parent.parent / ".env"
            if env_path.is_file():
                for line in env_path.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if line.startswith("TUSHARE_TOKEN=") and "=" in line:
                        v = line.split("=", 1)[1].strip()
                        if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
                            v = v[1:-1]
                        token = v
                        os.environ.setdefault("TUSHARE_TOKEN", token)
                        break
        if not token:
            raise TushareSkillUnavailable(
                "TUSHARE_TOKEN 未配置；请在 .env 中设置（tushare.pro 注册可得）"
            )
        try:
            import tushare as ts  # type: ignore
        except ImportError as e:
            raise TushareSkillUnavailable(
                "tushare 包未安装；pip install tushare 后重启服务"
            ) from e
        ts.set_token(token)
        self._pro = ts.pro_api()

    def get_stock_daily(self, ts_code, start_date, end_date):
        return self._pro.daily(
            ts_code=ts_code,
            start_date=_normalize_date(start_date),
            end_date=_normalize_date(end_date),
        )

    def get_index_daily(self, ts_code, start_date, end_date):
        return self._pro.index_daily(
            ts_code=ts_code,
            start_date=_normalize_date(start_date),
            end_date=_normalize_date(end_date),
        )

    def get_financial_indicator(self, ts_code, start_date, end_date):
        return self._pro.fina_indicator(
            ts_code=ts_code,
            start_date=_normalize_date(start_date),
            end_date=_normalize_date(end_date),
        )

    def get_income_statement(self, ts_code, start_date, end_date):
        return self._pro.income(
            ts_code=ts_code,
            start_date=_normalize_date(start_date),
            end_date=_normalize_date(end_date),
        )

    def get_stock_info(self, ts_code):
        df = self._pro.stock_basic(ts_code=ts_code)
        if hasattr(df, "to_dict") and len(df) > 0:
            return df.iloc[0].to_dict()
        return {}


def _get_client():
    # 优先外部 skill
    try:
        TushareAPI = _load_api_client_class()
        return TushareAPI()
    except TushareSkillUnavailable as skill_err:
        # 回退：pip tushare + TUSHARE_TOKEN 直连
        try:
            return _DirectTushareAPI()
        except TushareSkillUnavailable as direct_err:
            raise TushareSkillUnavailable(
                f"skill={skill_err}; 直连={direct_err}"
            ) from direct_err
    except Exception as e:
        # 其他错误，也尝试回退
        try:
            return _DirectTushareAPI()
        except TushareSkillUnavailable:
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
