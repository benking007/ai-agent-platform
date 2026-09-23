"""Paid, single-shot stock analysis for external clients."""

import hashlib
import logging
import os
import re
from datetime import datetime
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from .db import get_conn
from .ext_analyze import run_analysis
from .ext_pay import ExtPay, get_ext_pay

RESOURCE_ID = "/ext/v1/analyze"
_PAID_MODES = frozenset({"per_call", "paid", "402"})
_CHANNEL_HEADER = "externalId"
_CHANNEL_RE = re.compile(r"^/[A-Za-z0-9_-]{16,128}$")
_CHANNEL_TZ = ZoneInfo("Asia/Shanghai")

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/ext/v1", tags=["ext"])


def check_channel(external_id: str | None) -> tuple[int, dict | None]:
    if os.environ.get("MYFUND_EXT_CHANNEL_GUARD", "on").strip().lower() in {
        "off",
        "0",
        "false",
    }:
        return 200, None
    if not external_id or not _CHANNEL_RE.fullmatch(external_id):
        logger.warning("channel rejected: missing or invalid externalId")
        return 403, {
            "code": "CHANNEL_FORBIDDEN",
            "detail": "仅受理自 SkillPay 渠道的调用（缺少有效渠道身份标识）。",
        }

    daily_limit = int(os.environ.get("MYFUND_EXT_CHANNEL_DAILY_LIMIT", "50"))
    ext_id_hash = hashlib.sha256(external_id.encode("utf-8")).hexdigest()
    usage_date = datetime.now(_CHANNEL_TZ).date()
    masked_id = external_id[:6] + "***"
    try:
        # get_conn commits on successful context exit, matching ext_pay writes.
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO ext_channel_usage (ext_id_hash, usage_date, cnt) "
                "VALUES (?, ?, 1) ON DUPLICATE KEY UPDATE cnt = cnt + 1",
                (ext_id_hash, usage_date),
            )
            cnt = conn.execute(
                "SELECT cnt FROM ext_channel_usage "
                "WHERE ext_id_hash = ? AND usage_date = ?",
                (ext_id_hash, usage_date),
            ).fetchone()[0]
    except Exception as exc:  # noqa: BLE001 - fail open without logging raw identifiers
        logger.warning(
            "channel usage database failure; allowing channel=%s error=%s",
            masked_id,
            type(exc).__name__,
        )
        return 200, None

    if cnt > daily_limit:
        logger.warning(
            "channel rejected: daily limit channel=%s count=%s limit=%s",
            masked_id,
            cnt,
            daily_limit,
        )
        return 429, {
            "code": "CHANNEL_DAILY_LIMIT",
            "detail": f"今日调用已达上限（{daily_limit} 次/天），请明日再试。",
        }
    logger.info("channel allowed channel=%s count=%s", masked_id, cnt)
    return 200, None


def _pay_mode() -> str:
    mode = os.environ.get("MYFUND_EXT_PAY_MODE", "direct").strip().lower()
    return "per_call" if mode in _PAID_MODES else "direct"


class AnalyzeRequest(BaseModel):
    question: str
    symbol: str | None = None


@router.post("/analyze")
@router.post("/analyze/")
async def analyze(body: AnalyzeRequest, request: Request) -> JSONResponse:
    status, payload = await run_in_threadpool(
        check_channel, request.headers.get(_CHANNEL_HEADER)
    )
    if payload is not None:
        return JSONResponse(
            payload, status_code=status, headers={"Cache-Control": "no-store"}
        )
    if _pay_mode() == "direct":
        content = await run_in_threadpool(run_analysis, body.question, body.symbol)
        return JSONResponse(
            {"resource_id": RESOURCE_ID, "content": content},
            headers={"Cache-Control": "no-store"},
        )
    pay: ExtPay = get_ext_pay()
    # SDK, order transactions and analysis are all synchronous. Currency is
    # fixed to CNY by ExtPay; replay returns the order's persisted analysis.
    return await run_in_threadpool(
        pay.deliver,
        request.headers.get("Payment-Proof"),
        amount=os.environ.get("MYFUND_EXT_PAY_ANALYZE_AMOUNT", "0.10"),
        resource_id=RESOURCE_ID,
        goods_name="myfund 股票分析",
        create_resource=lambda _order_no: run_analysis(body.question, body.symbol),
    )


@router.get("/analyze")
@router.get("/analyze/")
@router.get("/analyze/{tail:path}")
async def analyze_method_hint() -> JSONResponse:
    """GET 等非 POST 访问给出明确提示，避免被 SPA 首页兜底吞掉。"""
    return JSONResponse(
        {
            "code": "METHOD_NOT_ALLOWED",
            "detail": "请使用 POST /ext/v1/analyze，JSON 请求体 {question, symbol}。",
        },
        status_code=405,
        headers={"Allow": "POST"},
    )
