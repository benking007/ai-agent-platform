#!/usr/bin/env python3
"""
市场情绪追踪 - FastAPI 服务

提供 HTTP API 接口，供其他 Agent 调用，获取五因子情绪分析结果和操作建议。

启动方式:
    python api.py                           # 开发模式
    uvicorn api:app --host 0.0.0.0 --port 8080  # 生产模式
"""

import logging
import os
from datetime import datetime
from typing import Optional

from fastapi import FastAPI, Query
from fastapi.responses import FileResponse, JSONResponse

from xueqiu_scraper import XueqiuScraper, generate_mock_data
from sentiment_analyzer import SentimentAnalyzer
from market_data import MarketDataCollector
from multi_factor import MultiFactorModel
from report_generator import ReportGenerator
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
        "**核心能力：**\n"
        "- 综合情绪评分与操作建议\n"
        "- 五因子明细评分\n"
        "- 市场行情概览\n"
        "- HTML 可视化报告生成\n\n"
        "**数据来源：** 社区讨论、同花顺快讯、北向资金、涨跌停统计、指数K线、机构龙虎榜等"
    ),
    version="1.0.0",
)


# ================================================================
#  核心分析逻辑（复用 main.py 的流程）
# ================================================================

def _run_full_analysis(cookie: str = None, count: int = 50, use_mock: bool = False) -> dict:
    """执行完整的五因子分析流程"""

    # 1. 社区帖子
    posts = []
    is_mock = use_mock

    if use_mock:
        posts = generate_mock_data()
    else:
        try:
            scraper = XueqiuScraper(cookie=cookie or config.XUEQIU_COOKIE)
            result = scraper.fetch_all(count=count)
            posts = result["posts"]
            is_mock = result.get("is_mock", False)
        except Exception as e:
            logger.warning(f"社区数据采集失败: {e}，使用模拟数据")
            posts = generate_mock_data()
            is_mock = True

    if not posts:
        posts = generate_mock_data()
        is_mock = True

    # 2. 市场数据
    market_collector = MarketDataCollector()
    market_data = {}
    try:
        market_data = market_collector.collect_all()
    except Exception as e:
        logger.warning(f"市场数据采集部分失败: {e}")

    # 3. 文本情感分析
    analyzer = SentimentAnalyzer()
    analysis = analyzer.run_full_analysis(posts)

    # 4. 同花顺快讯情感
    flash_scores = []
    ths_flash = market_data.get("ths_flash", [])
    if ths_flash:
        for item in ths_flash:
            text = item.get("title", "")
            summary = item.get("summary", "")
            full = text + " " + summary if summary else text
            r = analyzer.analyze_text(full)
            flash_scores.append(r["adjusted_score"])

    # 5. 五因子分析
    model = MultiFactorModel()
    advice = model.run_analysis(
        text_avg_score=analysis["distribution"]["avg_score"],
        flash_scores=flash_scores if flash_scores else None,
        market_data=market_data,
    )

    return {
        "analysis": analysis,
        "advice": advice,
        "market_data": market_data,
        "is_mock": is_mock,
        "post_count": len(posts),
        "flash_count": len(flash_scores),
    }


# ================================================================
#  API 端点
# ================================================================

@app.get("/health", tags=["系统"])
def health_check():
    """健康检查"""
    return {
        "status": "ok",
        "timestamp": datetime.now().isoformat(),
        "version": "1.0.0",
    }


@app.get("/api/v1/sentiment/analysis", tags=["情绪分析"])
def sentiment_analysis(
    cookie: Optional[str] = Query(None, description="社区 Cookie（不传则使用配置或模拟数据）"),
    count: int = Query(50, ge=5, le=200, description="获取帖子数量"),
    mock: bool = Query(False, description="强制使用模拟数据"),
):
    """
    🎯 完整五因子情绪分析（核心接口）

    返回综合评分、操作建议、五因子明细、情感分布、关键词等全部分析结果。

    **适用场景：** Agent 需要获取完整的市场情绪画像和操作建议。
    """
    result = _run_full_analysis(cookie=cookie, count=count, use_mock=mock)
    advice = result["advice"]
    analysis = result["analysis"]

    return {
        "timestamp": datetime.now().isoformat(),
        "is_mock": result["is_mock"],
        "post_count": result["post_count"],
        "flash_count": result["flash_count"],
        # 综合结论
        "composite_score": advice["composite_score"],
        "level": advice["level"],
        # 操作建议
        "advice": {
            "action": advice["action"],
            "direction": advice["direction"],
            "signal_icon": advice["signal_icon"],
            "risk": advice["risk"],
            "confidence": advice["confidence"],
            "reasoning": advice["reasoning"],
            "tips": advice["tips"],
        },
        # 五因子评分
        "factors": {
            k: {
                "score": advice["factors"][k]["score"],
                "weight": config.FACTOR_WEIGHTS.get(k, 0),
                "detail": advice["factors"][k].get("detail", {}),
            }
            for k in advice["factors"]
        },
        # 动态市场要点
        "dynamic_tips": advice.get("dynamic_tips", []),
        # 情感分布
        "distribution": analysis["distribution"],
        # 关键词
        "keywords": analysis["keywords"][:10],
        # 数据源状态
        "data_sources": result["market_data"].get("sources_status", {}),
    }


@app.get("/api/v1/sentiment/advice", tags=["情绪分析"])
def sentiment_advice(
    cookie: Optional[str] = Query(None, description="社区 Cookie"),
    mock: bool = Query(False, description="强制使用模拟数据"),
):
    """
    📌 仅返回操作建议（轻量接口）

    只返回操作建议结论和综合评分，不含明细数据。

    **适用场景：** Agent 只需要快速获取"今天该怎么操作"的结论。
    """
    result = _run_full_analysis(cookie=cookie, use_mock=mock)
    advice = result["advice"]

    return {
        "timestamp": datetime.now().isoformat(),
        "composite_score": advice["composite_score"],
        "level": advice["level"],
        "action": advice["action"],
        "direction": advice["direction"],
        "signal_icon": advice["signal_icon"],
        "risk": advice["risk"],
        "confidence": advice["confidence"],
        "reasoning": advice["reasoning"],
        "tips": advice["tips"],
        "dynamic_tips": advice.get("dynamic_tips", []),
    }


@app.get("/api/v1/sentiment/factors", tags=["情绪分析"])
def sentiment_factors(
    cookie: Optional[str] = Query(None, description="社区 Cookie"),
    mock: bool = Query(False, description="强制使用模拟数据"),
):
    """
    📊 五因子评分明细

    返回五个因子的详细评分和计算过程。

    **因子说明：**
    - `text_sentiment` (25%): 社区情绪 — 社区帖子 + 快讯情感分析
    - `fund_flow` (20%): 资金面 — 北向资金 + 机构龙虎榜
    - `market_breadth` (25%): 市场面 — 涨跌停比 + 涨跌家数 + 成交额 + 指数涨幅
    - `technical` (15%): 技术面 — 均线偏离 + 动能 + 波动率
    - `emotion_strength` (15%): 情绪强度 — 涨停池规模 + 连板 + 题材集中度
    """
    result = _run_full_analysis(cookie=cookie, use_mock=mock)
    advice = result["advice"]

    factors_detail = {}
    for k, v in advice["factors"].items():
        factors_detail[k] = {
            "score": v["score"],
            "weight": config.FACTOR_WEIGHTS.get(k, 0),
            "weighted_contribution": round(v["score"] * config.FACTOR_WEIGHTS.get(k, 0), 4),
            "detail": v.get("detail", {}),
        }

    return {
        "timestamp": datetime.now().isoformat(),
        "composite_score": advice["composite_score"],
        "factors": factors_detail,
    }


@app.get("/api/v1/market/overview", tags=["市场数据"])
def market_overview():
    """
    📈 市场行情概览

    返回当前市场的实时行情、涨跌停统计、北向资金、情绪强度等数据。

    **无需 Cookie，** 数据来自 AKShare 和私有金融 API。
    """
    collector = MarketDataCollector()
    data = collector.collect_all()

    result = {
        "timestamp": datetime.now().isoformat(),
        "collected_at": data.get("collected_at"),
        "sources_status": data.get("sources_status", {}),
    }

    # 实时行情
    if data.get("realtime_quotes"):
        result["index_quotes"] = [
            {
                "name": q.get("name"),
                "symbol": q.get("symbol"),
                "last": q.get("last"),
                "change_percent": q.get("change_percent"),
                "change": q.get("change"),
            }
            for q in data["realtime_quotes"]
        ]

    # 涨跌停
    if data.get("limit_stats"):
        result["limit_stats"] = data["limit_stats"]

    # 北向资金
    if data.get("north_fund"):
        result["north_fund"] = {
            "net_inflow_billion": data["north_fund"].get("net_inflow_billion"),
            "up_count": data["north_fund"].get("up_count"),
            "down_count": data["north_fund"].get("down_count"),
        }

    # 情绪强度摘要
    if data.get("emo_strength"):
        emo = data["emo_strength"]
        result["emo_strength"] = {
            "total_count": emo.get("count", 0),
            "pool_names": emo.get("pool_names", []),
        }

    # 机构共识摘要
    if data.get("org_consensus"):
        org = data["org_consensus"]
        items = org.get("items", [])
        net_buy = sum(it.get("net_buy_amt", 0) for it in items)
        result["org_consensus"] = {
            "count": org.get("count", 0),
            "total_net_buy_billion": round(net_buy / 1e8, 2),
        }

    return result


@app.get("/api/v1/report/generate", tags=["报告"])
def generate_report(
    cookie: Optional[str] = Query(None, description="社区 Cookie"),
    count: int = Query(50, ge=5, le=200, description="获取帖子数量"),
    mock: bool = Query(False, description="强制使用模拟数据"),
):
    """
    📄 生成 HTML 可视化报告

    执行完整分析并生成 HTML 报告文件，返回报告文件路径。

    **注意：** 此接口耗时较长（约 15-30 秒），请设置充足的超时时间。
    """
    result = _run_full_analysis(cookie=cookie, count=count, use_mock=mock)
    advice = result["advice"]
    analysis = result["analysis"]

    # 行情数据
    market_data_display = result["market_data"].get("realtime_quotes")

    generator = ReportGenerator()
    report_path = generator.generate(
        analysis_data=analysis,
        market_data=market_data_display,
        is_mock=result["is_mock"],
        advice=advice,
    )

    abs_path = os.path.abspath(report_path)

    return {
        "timestamp": datetime.now().isoformat(),
        "report_path": abs_path,
        "report_filename": os.path.basename(report_path),
        "composite_score": advice["composite_score"],
        "level": advice["level"],
        "action": advice["action"],
    }


@app.get("/api/v1/report/download/{filename}", tags=["报告"])
def download_report(filename: str):
    """
    📥 下载已生成的 HTML 报告

    通过 `/api/v1/report/generate` 获取 `report_filename` 后，调用此接口下载。
    """
    filepath = os.path.join(config.DEFAULT_OUTPUT_DIR, filename)
    if not os.path.exists(filepath):
        return JSONResponse(status_code=404, content={"error": f"报告文件不存在: {filename}"})
    return FileResponse(filepath, media_type="text/html", filename=filename)


# ================================================================
#  启动入口
# ================================================================

if __name__ == "__main__":
    import uvicorn

    print()
    print("=" * 60)
    print("  📡 市场情绪追踪 API 服务")
    print(f"  🌐 http://{config.API_HOST}:{config.API_PORT}")
    print(f"  📖 http://{config.API_HOST}:{config.API_PORT}/docs")
    print("=" * 60)
    print()

    uvicorn.run(
        "api:app",
        host=config.API_HOST,
        port=config.API_PORT,
        reload=False,
    )
