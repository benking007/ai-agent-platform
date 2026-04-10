#!/usr/bin/env python3
"""
市场情绪追踪 - FastAPI 服务

所有分析接口读取定时任务预生成的缓存结果，不进行实时分析，
避免因多用户调用导致数据源被反爬。

启动方式:
    python api.py                                # 开发模式（内嵌调度器）
    python api.py --no-scheduler                  # 仅 API（需单独启动 scheduler.py）
    uvicorn api:app --host 0.0.0.0 --port 8080   # 生产模式（需单独启动 scheduler.py）
"""

import argparse
import json
import logging
import os
from datetime import datetime
from typing import Optional

from fastapi import FastAPI, Query
from fastapi.responses import FileResponse, JSONResponse

from scheduler import load_cache, run_once, start_scheduler_thread
import config

# 日志
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
logger = logging.getLogger("api")

# FastAPI 应用
app = FastAPI(
    title="市场情绪追踪 API",
    description=(
        "基于五因子模型（社区情绪 + 资金面 + 市场面 + 技术面 + 情绪强度）的市场情绪分析服务。\n\n"
        "**⚡ 缓存模式：** 所有分析结果由定时任务预生成（A 股交易时段每 15 分钟更新），"
        "API 直接返回缓存结果，响应极快（<100ms），且不会因高频调用导致数据源被封。\n\n"
        "**数据来源：** 社区讨论、同花顺快讯、北向资金、涨跌停统计、指数K线、机构龙虎榜等"
    ),
    version="2.0.0",
)


# ================================================================
#  缓存读取
# ================================================================

def _get_cached_data() -> tuple[dict | None, str | None]:
    """
    读取缓存数据并检查有效性

    Returns:
        (data, error_msg) — data 为缓存数据，error_msg 为错误信息
    """
    data = load_cache()

    if data is None:
        return None, "缓存不存在，请等待定时任务首次执行，或手动运行: python scheduler.py --once"

    # 检查缓存是否过期
    generated_at = data.get("generated_at", "")
    try:
        gen_time = datetime.fromisoformat(generated_at)
        age_seconds = (datetime.now() - gen_time).total_seconds()
        if age_seconds > config.CACHE_MAX_AGE_SECONDS:
            return data, f"缓存已过期 ({int(age_seconds / 60)} 分钟前生成)，数据仅供参考"
    except (ValueError, TypeError):
        pass

    return data, None


def _cache_response(data: dict, warning: str = None) -> dict:
    """构建带缓存元信息的响应"""
    meta = {
        "cached": True,
        "generated_at": data.get("generated_at"),
        "elapsed_seconds": data.get("elapsed_seconds"),
        "is_mock": data.get("is_mock", False),
        "post_count": data.get("post_count", 0),
        "flash_count": data.get("flash_count", 0),
        "schedule_interval": f"{config.SCHEDULE_INTERVAL_MINUTES}分钟",
    }
    if warning:
        meta["warning"] = warning
    return meta


# ================================================================
#  API 端点
# ================================================================

@app.get("/health", tags=["系统"])
def health_check():
    """健康检查"""
    cache = load_cache()
    return {
        "status": "ok",
        "timestamp": datetime.now().isoformat(),
        "version": "2.0.0",
        "cache_available": cache is not None,
        "cache_generated_at": cache.get("generated_at") if cache else None,
    }


@app.get("/api/v1/sentiment/analysis", tags=["情绪分析"])
def sentiment_analysis():
    """
    🎯 完整五因子情绪分析（核心接口）

    返回综合评分、操作建议、五因子明细、情感分布、关键词等全部分析结果。

    **⚡ 缓存模式：** 数据由定时任务预生成，交易时段每 15 分钟更新一次。
    """
    data, warning = _get_cached_data()
    if data is None:
        return JSONResponse(status_code=503, content={"error": warning})

    return {
        "_meta": _cache_response(data, warning),
        "composite_score": data.get("composite_score"),
        "level": data.get("level"),
        "advice": data.get("advice"),
        "factors": data.get("factors"),
        "factor_scores": data.get("factor_scores"),
        "dynamic_tips": data.get("dynamic_tips"),
        "distribution": data.get("distribution"),
        "keywords": data.get("keywords"),
        "data_sources": data.get("data_sources"),
    }


@app.get("/api/v1/sentiment/advice", tags=["情绪分析"])
def sentiment_advice():
    """
    📌 仅返回操作建议（轻量接口）

    只返回操作建议结论和综合评分，不含因子明细。

    **适用场景：** Agent 只需要快速获取"今天该怎么操作"的结论。
    """
    data, warning = _get_cached_data()
    if data is None:
        return JSONResponse(status_code=503, content={"error": warning})

    return {
        "_meta": _cache_response(data, warning),
        "composite_score": data.get("composite_score"),
        "level": data.get("level"),
        **data.get("advice", {}),
        "dynamic_tips": data.get("dynamic_tips"),
    }


@app.get("/api/v1/sentiment/factors", tags=["情绪分析"])
def sentiment_factors():
    """
    📊 五因子评分明细

    返回五个因子的详细评分和计算过程。

    **因子说明：**
    - `text_sentiment` (25%): 社区情绪
    - `fund_flow` (20%): 资金面
    - `market_breadth` (25%): 市场面
    - `technical` (15%): 技术面
    - `emotion_strength` (15%): 情绪强度
    """
    data, warning = _get_cached_data()
    if data is None:
        return JSONResponse(status_code=503, content={"error": warning})

    return {
        "_meta": _cache_response(data, warning),
        "composite_score": data.get("composite_score"),
        "factors": data.get("factors"),
    }


@app.get("/api/v1/market/overview", tags=["市场数据"])
def market_overview():
    """
    📈 市场行情概览

    返回最近一次分析时的市场行情数据（指数、涨跌停、北向资金等）。
    """
    data, warning = _get_cached_data()
    if data is None:
        return JSONResponse(status_code=503, content={"error": warning})

    return {
        "_meta": _cache_response(data, warning),
        **data.get("market_summary", {}),
    }


@app.get("/api/v1/report/latest", tags=["报告"])
def latest_report():
    """
    📄 获取最新 HTML 报告信息

    返回最近一次定时任务生成的 HTML 报告文件路径和下载链接。
    """
    data, warning = _get_cached_data()
    if data is None:
        return JSONResponse(status_code=503, content={"error": warning})

    filename = data.get("report_filename")
    return {
        "_meta": _cache_response(data, warning),
        "report_filename": filename,
        "download_url": f"/api/v1/report/download/{filename}" if filename else None,
        "composite_score": data.get("composite_score"),
        "level": data.get("level"),
        "action": data.get("advice", {}).get("action"),
    }


@app.get("/api/v1/report/download/{filename}", tags=["报告"])
def download_report(filename: str):
    """📥 下载 HTML 报告文件"""
    filepath = os.path.join(config.DEFAULT_OUTPUT_DIR, filename)
    if not os.path.exists(filepath):
        return JSONResponse(status_code=404, content={"error": f"报告文件不存在: {filename}"})
    return FileResponse(filepath, media_type="text/html", filename=filename)


@app.post("/api/v1/admin/refresh", tags=["管理"])
def admin_refresh(
    cookie: Optional[str] = Query(None, description="社区 Cookie"),
):
    """
    🔄 手动触发一次分析刷新

    **注意：** 此接口会实时执行分析（约 15-30 秒），仅供管理员手动刷新使用，
    不要频繁调用。
    """
    try:
        data = run_once(cookie=cookie)
        return {
            "status": "ok",
            "generated_at": data.get("generated_at"),
            "composite_score": data.get("composite_score"),
            "level": data.get("level"),
            "action": data.get("advice", {}).get("action"),
        }
    except Exception as e:
        return JSONResponse(status_code=500, content={"error": str(e)})


# ================================================================
#  启动入口
# ================================================================

def start_app(with_scheduler: bool = True, cookie: str = None):
    """启动 API 服务"""
    import uvicorn

    if with_scheduler:
        # 内嵌调度器线程
        start_scheduler_thread(cookie=cookie)

    print()
    print("=" * 60)
    print("  📡 市场情绪追踪 API 服务 (v2.0 缓存模式)")
    print(f"  🌐 http://{config.API_HOST}:{config.API_PORT}")
    print(f"  📖 http://{config.API_HOST}:{config.API_PORT}/docs")
    if with_scheduler:
        print(f"  ⏰ 内嵌调度器: 每 {config.SCHEDULE_INTERVAL_MINUTES} 分钟更新")
    else:
        print("  ⚠️  无调度器，请单独启动: python scheduler.py")
    print("=" * 60)
    print()

    uvicorn.run("api:app", host=config.API_HOST, port=config.API_PORT, reload=False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="市场情绪追踪 API 服务")
    parser.add_argument(
        "--no-scheduler", action="store_true",
        help="不启动内嵌调度器（需单独运行 scheduler.py）",
    )
    parser.add_argument(
        "--cookie", type=str, default=None,
        help="社区 Cookie（传递给调度器）",
    )
    args = parser.parse_args()

    start_app(with_scheduler=not args.no_scheduler, cookie=args.cookie)
