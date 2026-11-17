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

from app.auth import _NO_PASSWORD_MARK
from app.db import get_conn
from .ext_analyze import run_analysis
from .ext_billing_port import (
    Sale,
    canonical_input_json,
    fulfill_direct,
    fulfill_paid,
)
from .ext_pay import ExtPay, get_ext_pay
from app.skillpay_registry import DbFailurePolicy, skill_by_id

RESOURCE_ID = "/ext/v1/analyze"
_PAID_MODES = frozenset({"per_call", "paid", "402"})
_CHANNEL_HEADER = "externalId"
_CHANNEL_RE = re.compile(r"^/[A-Za-z0-9_-]{16,128}$")
_CHANNEL_TZ = ZoneInfo("Asia/Shanghai")

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/ext/v1", tags=["ext"])


def get_or_create_channel_user(external_id: str) -> int:
    ext_id_hash = hashlib.sha256(external_id.encode("utf-8")).hexdigest()
    username = "skillpay-" + ext_id_hash[:20]
    masked_id = external_id[:6] + "***"
    now = datetime.now(_CHANNEL_TZ).strftime("%Y-%m-%d %H:%M:%S")
    with get_conn() as conn:
        conn.execute(
            "INSERT INTO `user` (username, password_hash, role, account_kind, "
            "external_id_hash, external_id_masked, display_name, last_seen_at) "
            "VALUES (?, ?, 'user', 'skillpay', ?, ?, ?, ?) "
            "ON DUPLICATE KEY UPDATE last_seen_at = VALUES(last_seen_at), "
            "id = LAST_INSERT_ID(id)",
            (
                username,
                _NO_PASSWORD_MARK,
                ext_id_hash,
                masked_id,
                "SkillPay 用户 " + masked_id,
                now,
            ),
        )
        return int(
            conn.execute(
                "SELECT id FROM `user` WHERE external_id_hash = ?", (ext_id_hash,)
            ).fetchone()[0]
        )


def check_channel(
    request: Request, on_db_failure: DbFailurePolicy
) -> tuple[int, dict | None]:
    """可选渠道依赖。失败策略由调用方传入，不在这里默认放行。"""
    external_id = request.headers.get(_CHANNEL_HEADER)
    names = "|".join(sorted(name.lower() for name in request.headers))
    diag = "absent"
    if external_id is not None:
        diag = (
            f"len={len(external_id)} head3={external_id[:3]!r} "
            f"re_ok={bool(_CHANNEL_RE.fullmatch(external_id))}"
        )
    logger.warning("ext channel diag: names=%s externalId=%s", names, diag)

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
    try:
        user_id = get_or_create_channel_user(external_id)
        # get_conn commits on successful context exit, matching ext_pay writes.
        with get_conn() as conn:
            conn.execute(
                "INSERT INTO ext_channel_usage (ext_id_hash, usage_date, cnt, user_id) "
                "VALUES (?, ?, 1, ?) ON DUPLICATE KEY UPDATE cnt = cnt + 1, "
                "user_id = VALUES(user_id)",
                (ext_id_hash, usage_date, user_id),
            )
            cnt = conn.execute(
                "SELECT cnt FROM ext_channel_usage "
                "WHERE ext_id_hash = ? AND usage_date = ?",
                (ext_id_hash, usage_date),
            ).fetchone()[0]
    except Exception as exc:  # noqa: BLE001 - policy decides; never log raw identifiers
        if on_db_failure is DbFailurePolicy.ALLOW:
            logger.warning(
                "channel usage database failure; allowing channel=%s error=%s",
                diag,
                type(exc).__name__,
            )
            return 200, None
        logger.warning(
            "channel usage database failure; rejecting channel=%s error=%s",
            diag,
            type(exc).__name__,
        )
        return 503, {
            "code": "CHANNEL_UNAVAILABLE",
            "detail": "渠道用量暂时无法核验，请稍后重试。",
        }

    if cnt > daily_limit:
        logger.warning(
            "channel rejected: daily limit channel=%s count=%s limit=%s",
            diag,
            cnt,
            daily_limit,
        )
        return 429, {
            "code": "CHANNEL_DAILY_LIMIT",
            "detail": f"今日调用已达上限（{daily_limit} 次/天），请明日再试。",
        }
    logger.info("channel allowed channel=%s user_id=%s count=%s", diag, user_id, cnt)
    return 200, None


def _pay_mode() -> str:
    mode = os.environ.get("MYFUND_EXT_PAY_MODE", "direct").strip().lower()
    return "per_call" if mode in _PAID_MODES else "direct"


class AnalyzeRequest(BaseModel):
    question: str
    symbol: str | None = None


def _analysis_sale(body: AnalyzeRequest, request: Request) -> Sale:
    skill = skill_by_id("myfund-stock-analysis")
    if skill is None:
        raise RuntimeError("缺少股票分析注册行")
    subject = request.headers.get(_CHANNEL_HEADER) or ""
    return Sale(
        skill_id=skill.skill_id,
        subject=subject,
        canonical_input=canonical_input_json(
            {"question": body.question, "symbol": body.symbol}
        ),
        amount=os.environ.get("MYFUND_EXT_PAY_ANALYZE_AMOUNT", "0.10"),
        goods_name="myfund 股票分析",
    )


def _analysis_factory(question: str, symbol: str | None):
    def create(order_no: str | None = None):
        # 订单号是这一次分析的幂等键。direct 没有订单，不传。
        if order_no:
            return run_analysis(question, symbol, idempotency_key=order_no)
        return run_analysis(question, symbol)

    return create


@router.post("/analyze")
@router.post("/analyze/")
async def analyze(body: AnalyzeRequest, request: Request) -> JSONResponse:
    skill = skill_by_id("myfund-stock-analysis")
    if skill is None or skill.channel_db_failure is None:
        raise RuntimeError("股票分析必须显式声明渠道用量失败策略")
    status, payload = await run_in_threadpool(
        check_channel, request, skill.channel_db_failure
    )
    if payload is not None:
        return JSONResponse(
            payload, status_code=status, headers={"Cache-Control": "no-store"}
        )
    sale = _analysis_sale(body, request)
    factory = _analysis_factory(body.question, body.symbol)
    if _pay_mode() == "direct":
        content = await run_in_threadpool(fulfill_direct, sale, factory)
        return JSONResponse(
            {"resource_id": RESOURCE_ID, "content": content},
            headers={"Cache-Control": "no-store"},
        )
    pay: ExtPay = get_ext_pay()
    # SDK, order transactions and analysis are all synchronous. Currency is
    # fixed to CNY by ExtPay; replay returns the order's persisted analysis.
    return await run_in_threadpool(
        fulfill_paid,
        sale,
        factory,
        pay,
        request.headers.get("Payment-Proof"),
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
