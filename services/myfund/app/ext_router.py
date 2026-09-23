"""Paid, single-shot stock analysis for external clients."""

import os

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from .ext_analyze import run_analysis
from .ext_pay import ExtPay, get_ext_pay

RESOURCE_ID = "/ext/v1/analyze"
_PAID_MODES = frozenset({"per_call", "paid", "402"})

router = APIRouter(prefix="/ext/v1", tags=["ext"])


def _pay_mode() -> str:
    mode = os.environ.get("MYFUND_EXT_PAY_MODE", "direct").strip().lower()
    return "per_call" if mode in _PAID_MODES else "direct"


class AnalyzeRequest(BaseModel):
    question: str
    symbol: str | None = None


@router.post("/analyze")
@router.post("/analyze/")
async def analyze(body: AnalyzeRequest, request: Request) -> JSONResponse:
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
