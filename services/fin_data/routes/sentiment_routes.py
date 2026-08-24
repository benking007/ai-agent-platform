# -*- coding: utf-8 -*-
"""
情绪分析 API 路由：/api/v1/sentiment/...

读取定时任务预生成的缓存结果（存储在 SQLite sentiment_cache 表中），
不进行实时分析，避免因多用户调用导致数据源被反爬。
"""

import copy
import os
import time
from datetime import datetime
from typing import Any

from fastapi import APIRouter
from fastapi.responses import FileResponse, JSONResponse

from core._error_utils import safe_error
from core._timeutil import BJ_TZ

from core.db import get_sentiment_cache_latest
from sentiment import config

router = APIRouter(prefix="/api/v1/sentiment", tags=["sentiment"])

_LATEST_CACHE: tuple[float, dict | None, str | None] | None = None


def _cache_ttl_seconds() -> int:
    try:
        return max(0, int(os.getenv("FIN_DATA_SENTIMENT_CACHE_TTL_SECONDS", "60")))
    except (TypeError, ValueError):
        return 60


def _get_latest_cache() -> tuple[dict | None, str | None]:
    """获取最新缓存，返回 (data, warning)"""
    global _LATEST_CACHE
    ttl = _cache_ttl_seconds()
    now_ts = time.time()
    if ttl > 0 and _LATEST_CACHE and _LATEST_CACHE[0] > now_ts:
        data, warning = _LATEST_CACHE[1], _LATEST_CACHE[2]
        return copy.deepcopy(data), warning

    try:
        rows = get_sentiment_cache_latest(limit=1, ensure_schema=False)
    except Exception as e:
        return None, f"情绪缓存读取失败: {type(e).__name__}"
    if not rows:
        return None, "缓存不存在，请等待定时任务首次执行，或手动触发: POST /api/v1/sentiment/refresh"
    data = rows[0]

    # 检查过期（超过1小时）
    try:
        created_at = data.get("created_at")
        gen_time = created_at if isinstance(created_at, datetime) else datetime.fromisoformat(str(created_at or ""))
        now_dt = datetime.now(gen_time.tzinfo) if gen_time.tzinfo else datetime.now(BJ_TZ).replace(tzinfo=None)
        age = (now_dt - gen_time).total_seconds()
        if age > 3600:
            warning = f"缓存已过期 ({int(age / 60)} 分钟前生成)，数据仅供参考"
            if ttl > 0:
                _LATEST_CACHE = (time.time() + ttl, copy.deepcopy(data), warning)
            return data, warning
    except (ValueError, TypeError):
        warning = "缓存生成时间格式异常，数据仅供参考"
        if ttl > 0:
            _LATEST_CACHE = (now_ts + ttl, copy.deepcopy(data), warning)
        return data, warning

    if ttl > 0:
        _LATEST_CACHE = (now_ts + ttl, copy.deepcopy(data), None)
    return data, None


def _as_dict(value: Any) -> dict:
    return value if isinstance(value, dict) else {}


def _as_list(value: Any) -> list:
    return value if isinstance(value, list) else []


def _as_iso_datetime(value: Any) -> str | None:
    if isinstance(value, datetime):
        return value.isoformat(timespec="seconds")
    return str(value) if value else None


def _to_float(value: Any, default: float | None = None) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _level_from_score(score: Any) -> dict:
    number = _to_float(score, 0.5)
    if number is None:
        number = 0.5
    score = max(0.0, min(1.0, number))
    for level in config.SENTIMENT_LEVELS:
        if level["min"] <= score < level["max"] or (score == 1.0 and level["max"] == 1.0):
            return {
                "name": level["name"],
                "color": level["color"],
                "position": round(score * 100, 1),
                "score": round(score, 4),
            }
    return {
        "name": config.SENTIMENT_LEVELS[-1]["name"],
        "color": config.SENTIMENT_LEVELS[-1]["color"],
        "position": round(score * 100, 1),
        "score": round(score, 4),
    }


def _factor_scores(factors: dict) -> dict:
    scores = {}
    for key in config.FACTOR_WEIGHTS:
        factor = _as_dict(factors.get(key))
        score = _to_float(factor.get("score"), None)
        if score is not None:
            scores[key] = max(0.0, min(1.0, score))
    return scores


def _analysis_context(data: dict) -> dict:
    distribution = _as_dict(data.get("distribution"))
    return {
        "distribution": distribution,
        "keywords": _as_list(data.get("keywords")),
        "level": _level_from_score(distribution.get("avg_score", 0.5)),
    }


def _build_meta(data: dict, warning: str = None) -> dict:
    # guba 条数优先读顶层；否则从 factors.text_sentiment.detail 回填（DB 未单独存列）
    factors = _as_dict(data.get("factors"))
    text_sentiment = _as_dict(factors.get("text_sentiment"))
    text_detail = _as_dict(text_sentiment.get("detail"))
    meta = {
        "cached": True,
        "generated_at": _as_iso_datetime(data.get("created_at")),
        "post_count": data.get("post_count", 0),
        "flash_count": data.get("flash_count") or text_detail.get("flash_count", 0),
        "guba_stock_count": data.get("guba_stock_count") or text_detail.get("guba_stock_count", 0),
        "guba_fund_count": data.get("guba_fund_count") or text_detail.get("guba_fund_count", 0),
        "text_available": text_detail.get("available", True),
    }
    if warning:
        meta["warning"] = warning
    return meta


def _analysis_payload(data: dict, warning: str = None) -> dict:
    return {
        "_meta": _build_meta(data, warning),
        "composite_score": data.get("composite_score"),
        "level": data.get("level"),
        "advice": _as_dict(data.get("advice")),
        "factors": _as_dict(data.get("factors")),
        "dynamic_tips": _as_list(data.get("dynamic_tips")),
        "distribution": _as_dict(data.get("distribution")),
        "keywords": _as_list(data.get("keywords")),
        "market_summary": _as_dict(data.get("market_summary")),
    }


@router.get("/analysis")
def sentiment_analysis():
    """
    🎯 完整五因子情绪分析（核心接口）

    返回综合评分、操作建议、五因子明细、情感分布、关键词等全部分析结果。
    数据由定时任务预生成，交易时段每 15 分钟更新一次。
    """
    data, warning = _get_latest_cache()
    if data is None:
        return JSONResponse(status_code=503, content={"error": warning})

    return _analysis_payload(data, warning)


@router.get("/advice")
def sentiment_advice():
    """
    📌 操作建议（轻量结论 + 报告渲染字段）

    保留 action/direction 等轻量字段，同时附带 factors/factor_scores，
    供 HTML 报告生成器直接复用同一份 P0 结构。
    """
    data, warning = _get_latest_cache()
    if data is None:
        return JSONResponse(status_code=503, content={"error": warning})

    advice = _as_dict(data.get("advice"))
    factors = _as_dict(data.get("factors"))
    market_summary = _as_dict(data.get("market_summary"))
    return {
        "_meta": _build_meta(data, warning),
        "composite_score": data.get("composite_score"),
        "level": data.get("level"),
        "action": advice.get("action") or data.get("action"),
        "direction": advice.get("direction") or data.get("direction"),
        "signal_icon": advice.get("signal_icon", ""),
        "signal_color": advice.get("signal_color", ""),
        "risk": advice.get("risk", ""),
        "confidence": advice.get("confidence", ""),
        "reasoning": advice.get("reasoning", ""),
        "tips": _as_list(advice.get("tips")),
        "dynamic_tips": _as_list(data.get("dynamic_tips")),
        "factor_scores": _factor_scores(factors),
        "factor_names": config.FACTOR_NAMES,
        "factors": factors,
        "analysis": _analysis_context(data),
        "market_data": _as_list(market_summary.get("index_quotes")),
    }


@router.get("/factors")
def sentiment_factors():
    """
    📊 五因子评分明细

    - market_breadth (40%): 市场面
    - fund_flow (25%): 资金面
    - limit_stocks (15%): 涨跌停族
    - technical (10%): 技术面
    - emotion_strength (10%): 情绪强度

    text_sentiment 为社区文本参考项，不参与综合评分。
    """
    data, warning = _get_latest_cache()
    if data is None:
        return JSONResponse(status_code=503, content={"error": warning})

    return {
        "_meta": _build_meta(data, warning),
        "composite_score": data.get("composite_score"),
        "factors": _as_dict(data.get("factors")),
    }


@router.get("/market")
def sentiment_market():
    """📈 最近一次分析时的市场行情快照"""
    data, warning = _get_latest_cache()
    if data is None:
        return JSONResponse(status_code=503, content={"error": warning})

    return {
        "_meta": _build_meta(data, warning),
        "market_summary": _as_dict(data.get("market_summary")),
    }


@router.get("/report/latest")
def sentiment_report_latest():
    """📄 获取最新 HTML 报告的下载信息"""
    data, warning = _get_latest_cache()
    if data is None:
        return JSONResponse(status_code=503, content={"error": warning})

    filename = data.get("report_filename")
    return {
        "_meta": _build_meta(data, warning),
        "report_filename": filename,
        "download_url": f"/api/v1/sentiment/report/download/{filename}" if filename else None,
        "composite_score": data.get("composite_score"),
        "level": data.get("level"),
    }


@router.get("/report/download/{filename}")
def sentiment_report_download(filename: str):
    """📥 下载 HTML 报告文件

    SECURITY: filename 来自 URL，必须用 is_relative_to 校验目标在 output_dir
    内，否则 `..%2F..%2Fetc%2Fpasswd` 类输入可读任意文件。"""
    from pathlib import Path
    output_dir = Path(os.path.dirname(__file__)).resolve().parent / "sentiment" / "output"
    target = (output_dir / filename).resolve()
    if not target.is_relative_to(output_dir):
        return JSONResponse(status_code=400, content={"error": "invalid filename"})
    if target.suffix.lower() != ".html":
        return JSONResponse(status_code=400, content={"error": "only .html allowed"})
    if not target.exists() or not target.is_file():
        return JSONResponse(status_code=404, content={"error": f"报告文件不存在: {filename}"})
    return FileResponse(str(target), media_type="text/html", filename=target.name)


@router.post("/refresh")
def sentiment_refresh():
    """
    🔄 手动触发一次分析刷新

    执行完整的五因子分析（约 15-30 秒），结果写入 SQLite 缓存。
    社区文本来自东方财富股吧/基金吧 + 同花顺快讯，无需 Cookie。
    仅供管理员手动使用，不要频繁调用。
    """
    try:
        from crawl.crawl_sentiment import run_sentiment_crawl
        data = run_sentiment_crawl()
        global _LATEST_CACHE
        _LATEST_CACHE = None
        return {
            "status": "ok",
            "generated_at": data.get("created_at"),
            "composite_score": data.get("composite_score"),
            "level": data.get("level"),
            "action": data.get("advice", {}).get("action"),
            "post_count": data.get("post_count", 0),
            "flash_count": data.get("flash_count", 0),
        }
    except Exception as e:
        return safe_error("sentiment_refresh_failed", e)
