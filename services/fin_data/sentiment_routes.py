# -*- coding: utf-8 -*-
"""
情绪分析 API 路由：/api/v1/sentiment/...

读取定时任务预生成的缓存结果（存储在 SQLite sentiment_cache 表中），
不进行实时分析，避免因多用户调用导致数据源被反爬。
"""

import os

from fastapi import APIRouter
from fastapi.responses import FileResponse, JSONResponse

from _error_utils import safe_error

from db import get_sentiment_cache_latest, upsert_sentiment_cache

router = APIRouter(prefix="/api/v1/sentiment", tags=["sentiment"])


def _get_latest_cache() -> tuple[dict | None, str | None]:
    """获取最新缓存，返回 (data, warning)"""
    rows = get_sentiment_cache_latest(limit=1)
    if not rows:
        return None, "缓存不存在，请等待定时任务首次执行，或手动触发: POST /api/v1/sentiment/refresh"
    data = rows[0]

    # 检查过期（超过1小时）
    from datetime import datetime
    try:
        gen_time = datetime.fromisoformat(data.get("created_at", ""))
        age = (datetime.now() - gen_time).total_seconds()
        if age > 3600:
            return data, f"缓存已过期 ({int(age / 60)} 分钟前生成)，数据仅供参考"
    except (ValueError, TypeError):
        pass

    return data, None


def _build_meta(data: dict, warning: str = None) -> dict:
    # guba 条数优先读顶层；否则从 factors.text_sentiment.detail 回填（DB 未单独存列）
    text_detail = (
        (data.get("factors") or {})
        .get("text_sentiment", {})
        .get("detail", {})
    ) or {}
    meta = {
        "cached": True,
        "generated_at": data.get("created_at"),
        "post_count": data.get("post_count", 0),
        "flash_count": data.get("flash_count") or text_detail.get("flash_count", 0),
        "guba_stock_count": data.get("guba_stock_count") or text_detail.get("guba_stock_count", 0),
        "guba_fund_count": data.get("guba_fund_count") or text_detail.get("guba_fund_count", 0),
        "text_available": text_detail.get("available", True),
    }
    if warning:
        meta["warning"] = warning
    return meta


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

    return {
        "_meta": _build_meta(data, warning),
        "composite_score": data.get("composite_score"),
        "level": data.get("level"),
        "advice": data.get("advice", {}),
        "factors": data.get("factors", {}),
        "dynamic_tips": data.get("dynamic_tips", []),
        "distribution": data.get("distribution", {}),
        "keywords": data.get("keywords", []),
    }


@router.get("/advice")
def sentiment_advice():
    """
    📌 仅返回操作建议（轻量接口）

    只返回操作建议结论和综合评分，适合 Agent 快速获取今日操作方向。
    """
    data, warning = _get_latest_cache()
    if data is None:
        return JSONResponse(status_code=503, content={"error": warning})

    advice = data.get("advice", {})
    return {
        "_meta": _build_meta(data, warning),
        "composite_score": data.get("composite_score"),
        "level": data.get("level"),
        "action": advice.get("action") or data.get("action"),
        "direction": advice.get("direction") or data.get("direction"),
        "signal_icon": advice.get("signal_icon", ""),
        "risk": advice.get("risk", ""),
        "confidence": advice.get("confidence", ""),
        "reasoning": advice.get("reasoning", ""),
        "tips": advice.get("tips", []),
        "dynamic_tips": data.get("dynamic_tips", []),
    }


@router.get("/factors")
def sentiment_factors():
    """
    📊 五因子评分明细

    - text_sentiment (25%): 社区情绪
    - fund_flow (20%): 资金面
    - market_breadth (25%): 市场面
    - technical (15%): 技术面
    - emotion_strength (15%): 情绪强度
    """
    data, warning = _get_latest_cache()
    if data is None:
        return JSONResponse(status_code=503, content={"error": warning})

    return {
        "_meta": _build_meta(data, warning),
        "composite_score": data.get("composite_score"),
        "factors": data.get("factors", {}),
    }


@router.get("/market")
def sentiment_market():
    """📈 最近一次分析时的市场行情快照"""
    data, warning = _get_latest_cache()
    if data is None:
        return JSONResponse(status_code=503, content={"error": warning})

    return {
        "_meta": _build_meta(data, warning),
        "market_summary": data.get("market_summary", {}),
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
    output_dir = Path(os.path.dirname(__file__)).resolve() / "sentiment" / "output"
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
        from crawl_sentiment import run_sentiment_crawl
        data = run_sentiment_crawl()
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
