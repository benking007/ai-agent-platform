"""ASPD routes — 通达信（mootdx TCP 7709）系列端点。

3 个端点（都走 aspd_mootdx_client 进程级单例 + idle 保活 + TCP 重连）：
  - /f10                公司资料 9 大类文本（默认每类 truncate 4000）
  - /quote/realtime     五档实时盘口（1-50 只 / 次）
  - /transaction/recent 最近 N 笔逐笔（盘后空数组合法）
"""

from __future__ import annotations

from fastapi import APIRouter, Query
from fastapi.responses import JSONResponse

from aspd_mootdx_client import F10_CATEGORIES, MootdxError
from aspd_mootdx_client import f10 as mootdx_f10
from aspd_mootdx_client import quotes_realtime as mootdx_quotes_realtime
from aspd_mootdx_client import transaction_recent as mootdx_transaction

from ._common import bad_code_response, log, service_unavailable, validate_code

router = APIRouter()


@router.get("/f10")
def aspd_f10(
    code: str = Query(..., description="A 股代码 6 位数字"),
    categories: str = Query(
        "",
        description="逗号分隔的分类名（空 = 所有 9 类）。合法值：" + "/".join(F10_CATEGORIES),
    ),
    truncate: int = Query(
        4000,
        ge=0,
        le=50000,
        description="每类文本字符上限。0 = 不截断，默认 4000，避免一次 100KB+",
    ),
):
    """通达信 F10 公司资料（按分类返回文本）。

    分类参数空 = 全部 9 类，默认每类截断到 4000 字符。要某类全文显式传
    `truncate=0` + 单分类：`/f10?code=688017&categories=股东研究&truncate=0`
    """
    ok = validate_code(code)
    if not ok:
        return bad_code_response()
    code = ok

    cats: list[str] | None = None
    if categories:
        cats = [c.strip() for c in categories.split(",") if c.strip()]
        bad = [c for c in cats if c not in F10_CATEGORIES]
        if bad:
            return JSONResponse(
                status_code=400,
                content={
                    "error": "bad_category",
                    "detail": f"未知分类: {bad}",
                    "valid": list(F10_CATEGORIES),
                },
            )

    try:
        sections = mootdx_f10(code, cats)
    except MootdxError as e:
        log.warning("aspd.f10.upstream_failed code=%s err=%s", code, e)
        return service_unavailable(str(e), source="mootdx.tcp7709.f10")

    # truncate 每类
    truncated: dict[str, str] = {}
    truncated_keys: list[str] = []
    for k, v in sections.items():
        if truncate and len(v) > truncate:
            truncated[k] = v[:truncate]
            truncated_keys.append(k)
        else:
            truncated[k] = v

    return {
        "code": code,
        "categories": list(sections.keys()),
        "truncate": truncate,
        "truncated_keys": truncated_keys,
        "sections": truncated,
    }


@router.get("/quote/realtime")
def aspd_quote_realtime(
    codes: str = Query(..., description="逗号分隔的 6 位代码，1-50 只"),
):
    """通达信实时盘口（五档买卖 + 成交量 + servertime）。

    免风控、免 IP 限频，盘中可高频。盘后返回最后一个交易日的收盘快照。
    """
    code_list = [c.strip() for c in codes.split(",") if c.strip()]
    if not code_list:
        return JSONResponse(status_code=400, content={"error": "bad_codes", "detail": "codes 为空"})
    bad = [c for c in code_list if not (c.isdigit() and len(c) == 6)]
    if bad:
        return JSONResponse(
            status_code=400,
            content={"error": "bad_code", "detail": f"非法 code: {bad}"},
        )
    if len(code_list) > 50:
        return JSONResponse(
            status_code=400,
            content={"error": "too_many_codes", "detail": "codes 上限 50"},
        )

    try:
        rows = mootdx_quotes_realtime(code_list)
    except MootdxError as e:
        log.warning("aspd.quote_realtime.upstream_failed codes=%s err=%s", code_list, e)
        return service_unavailable(str(e), source="mootdx.tcp7709.quotes")

    return {"count": len(rows), "records": rows}


@router.get("/transaction/recent")
def aspd_transaction_recent(
    code: str = Query(..., description="A 股代码 6 位"),
    offset: int = Query(30, ge=1, le=2000, description="最近 N 笔，默认 30"),
):
    """通达信最近 N 笔逐笔成交（盘中实时）。盘后 records 空属正常。"""
    ok = validate_code(code)
    if not ok:
        return bad_code_response()
    code = ok

    try:
        rows = mootdx_transaction(code, offset)
    except MootdxError as e:
        log.warning("aspd.transaction.upstream_failed code=%s err=%s", code, e)
        return service_unavailable(str(e), source="mootdx.tcp7709.transaction")

    return {"code": code, "offset": offset, "count": len(rows), "records": rows}
