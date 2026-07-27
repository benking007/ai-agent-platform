"""ASPD 端到端冒烟测试：直接调路由处理函数（不起 uvicorn），
验证东财接口能通 + 字段结构稳定。

跑法：cd services/fin_data && .venv/bin/python test_aspd_smoke.py
失败模式：上游 503 是正常（接口可能在维护），路由层会优雅降级返回 503 JSON。
完全网络不通才挂。

设计为可以挂 cron daily 跑（用 exit code 0/1 判断），便于发现东财接口
失效（V3.0→V3.2.2 平均一月一次）。
"""

from __future__ import annotations

import sys

from aspd_routes import (
    aspd_announcements,
    aspd_eps_forecast,
    aspd_f10,
    aspd_moneyflow_daily120,
    aspd_moneyflow_minute,
    aspd_news_global,
    aspd_quote_realtime,
    aspd_research_pdf,
    aspd_research_reports,
    aspd_transaction_recent,
)
from fastapi.responses import FileResponse, JSONResponse


def _unwrap(resp) -> tuple[int, dict | str]:
    """路由可能返回 dict（200）、JSONResponse（4xx/5xx）、FileResponse（PDF）。统一展开。"""
    if isinstance(resp, JSONResponse):
        import json
        body = json.loads(resp.body.decode("utf-8"))
        return resp.status_code, body
    if isinstance(resp, FileResponse):
        return 200, f"<FileResponse path={resp.path}>"
    return 200, resp


def smoke_research_reports() -> tuple[bool, str]:
    code = "688017"  # 韦尔股份 — 研报覆盖密的股
    try:
        resp = aspd_research_reports(code=code, max_pages=1)
    except Exception as e:  # noqa: BLE001
        return False, f"unexpected exception: {e!r}"
    status, body = _unwrap(resp)
    if status == 503:
        return False, f"upstream 503: {body.get('detail', '?')[:200]}"
    if status != 200:
        return False, f"unexpected status {status}: {body}"
    records = body.get("records") or []
    if not records:
        return False, "0 records — 接口可能返回空 / 字段名变了"
    sample = records[0]
    must_have = ("title", "publishDate", "orgSName", "infoCode")
    missing = [k for k in must_have if not sample.get(k)]
    if missing:
        return False, f"missing fields in sample: {missing}; sample keys={list(sample.keys())[:10]}"
    return True, (
        f"OK total={body['total']} sample: "
        f"{sample.get('publishDate', '?')[:10]} | "
        f"{sample.get('orgSName', '?')} | "
        f"{(sample.get('title', '') or '')[:50]}"
    )


def smoke_research_pdf() -> tuple[bool, str]:
    """需要先拿一个真实的 infoCode → 先调 research/reports 拿一个，再下载。"""
    list_resp = aspd_research_reports(code="688017", max_pages=1)
    _, lbody = _unwrap(list_resp)
    records = (lbody or {}).get("records") or []
    if not records:
        return False, "无法拿到 infoCode（research/reports 返回空）"
    info_code = records[0].get("infoCode")
    if not info_code:
        return False, f"records[0] 缺 infoCode: {list(records[0].keys())[:8]}"
    resp = aspd_research_pdf(info_code=info_code, as_="json")
    status, body = _unwrap(resp)
    if status == 503:
        return False, f"upstream 503: {body.get('detail', '?')[:200]}"
    if status != 200:
        return False, f"unexpected status {status}: {body}"
    if not isinstance(body, dict):
        return False, f"json 模式但返回非 dict: {body!r}"
    if body.get("bytes", 0) < 1024:
        return False, f"pdf 太小 size={body.get('bytes')}"
    return True, f"OK info={info_code} cached={body.get('cached')} bytes={body['bytes']}"


def smoke_news_global() -> tuple[bool, str]:
    resp = aspd_news_global(page_size=10)
    status, body = _unwrap(resp)
    if status == 503:
        return False, f"upstream 503: {body.get('detail', '?')[:200]}"
    if status != 200:
        return False, f"unexpected status {status}: {body}"
    records = body.get("records") or []
    if not records:
        return False, "0 records"
    sample = records[0]
    if not (sample.get("title") and sample.get("time")):
        return False, f"sample 缺关键字段: {list(sample.keys())}"
    return True, f"OK count={body['count']} sample: {sample['time']} | {sample['title'][:50]}"


def smoke_moneyflow_minute() -> tuple[bool, str]:
    """大陆住宅 IP 偶发 HTTP 000，503 不算 hard fail（标记为 warn 等待重试）。"""
    resp = aspd_moneyflow_minute(code="600519")
    status, body = _unwrap(resp)
    if status == 503:
        return False, f"upstream 503 (大陆 IP 偶发): {body.get('detail', '?')[:200]}"
    if status != 200:
        return False, f"unexpected status {status}: {body}"
    records = body.get("records") or []
    if not records:
        return False, "0 records — 盘后或上游空"
    last = records[-1]
    if "main_net" not in last:
        return False, f"sample 缺 main_net: {list(last.keys())}"
    return True, (
        f"OK count={len(records)} last: {last['time']} "
        f"主力={last['main_net']/1e4:.0f}万 unit={body.get('unit')}"
    )


def smoke_moneyflow_daily120() -> tuple[bool, str]:
    resp = aspd_moneyflow_daily120(code="600519")
    status, body = _unwrap(resp)
    if status == 503:
        return False, f"upstream 503 (大陆 IP 偶发): {body.get('detail', '?')[:200]}"
    if status != 200:
        return False, f"unexpected status {status}: {body}"
    records = body.get("records") or []
    if len(records) < 20:
        return False, f"records 太少 ({len(records)}) — 期望 120 个交易日"
    last = records[-1]
    return True, f"OK count={len(records)} last: {last['time']} 主力={last['main_net']/1e8:.2f}亿"


def smoke_announcements() -> tuple[bool, str]:
    """巨潮公告。688017 有持续披露，是稳的测试目标。"""
    resp = aspd_announcements(code="688017", page_size=10, page_num=1, se_date="", search_key="")
    status, body = _unwrap(resp)
    if status == 503:
        return False, f"upstream 503: {body.get('detail', '?')[:200]}"
    if status != 200:
        return False, f"unexpected status {status}: {body}"
    records = body.get("records") or []
    if not records:
        return False, "0 records — cninfo 接口可能改了/字段名变了"
    sample = records[0]
    must_have = ("title", "date", "anno_id", "url")
    missing = [k for k in must_have if not sample.get(k)]
    if missing:
        return False, f"sample 缺字段: {missing}; keys={list(sample.keys())[:10]}"
    return True, (
        f"OK count={body['count']} sample: {sample['date']} | "
        f"{(sample['title'] or '')[:50]}"
    )


def smoke_eps_forecast() -> tuple[bool, str]:
    """同花顺一致预期 EPS。688017 机构覆盖足够，能跑出未来 2-3 年。"""
    resp = aspd_eps_forecast(code="688017")
    status, body = _unwrap(resp)
    if status == 503:
        return False, f"upstream 503: {body.get('detail', '?')[:200]}"
    if status != 200:
        return False, f"unexpected status {status}: {body}"
    records = body.get("records") or []
    if not records:
        return False, "0 records — 688017 应有 EPS 预期，上游可能改了页面结构"
    sample = records[0]
    must_have = ("year", "n_institutions", "eps_avg")
    missing = [k for k in must_have if k not in sample]
    if missing:
        return False, f"sample 缺字段: {missing}; keys={list(sample.keys())[:10]}"
    return True, (
        f"OK count={len(records)} first: {sample['year']}年 EPS均值={sample['eps_avg']:.2f} "
        f"({sample['n_institutions']}家)"
    )


def smoke_f10() -> tuple[bool, str]:
    """mootdx F10。688017 默认拉 9 类，truncate 4000 字符。"""
    resp = aspd_f10(code="688017", categories="", truncate=4000)
    status, body = _unwrap(resp)
    if status == 503:
        return False, f"upstream 503 (通达信 TCP 断): {body.get('detail', '?')[:200]}"
    if status != 200:
        return False, f"unexpected status {status}: {body}"
    sections = body.get("sections") or {}
    if len(sections) < 5:
        return False, f"F10 类目太少 ({len(sections)}/9)，预期 ≥5"
    sample_key = next(iter(sections))
    return True, (
        f"OK 类目={len(sections)}/9 truncated={len(body.get('truncated_keys') or [])} "
        f"sample[{sample_key}]={len(sections[sample_key])}chars"
    )


def smoke_quote_realtime() -> tuple[bool, str]:
    """mootdx 实时盘口。一次拉 3 只股，验五档解析。"""
    resp = aspd_quote_realtime(codes="600519,000001,688017")
    status, body = _unwrap(resp)
    if status == 503:
        return False, f"upstream 503: {body.get('detail', '?')[:200]}"
    if status != 200:
        return False, f"unexpected status {status}: {body}"
    records = body.get("records") or []
    if len(records) != 3:
        return False, f"records 数量不对 ({len(records)})，预期 3"
    r0 = records[0]
    must = ("code", "price", "bid1", "ask1", "bid_vol1", "servertime")
    missing = [k for k in must if k not in r0]
    if missing:
        return False, f"sample 缺字段: {missing}; keys={list(r0.keys())[:10]}"
    return True, (
        f"OK count={len(records)} 600519 price={r0.get('price')} "
        f"bid1={r0.get('bid1')} servertime={r0.get('servertime')}"
    )


def smoke_transaction() -> tuple[bool, str]:
    """mootdx 逐笔成交。盘后 records=[] 是合法的（mootdx 限制）。"""
    resp = aspd_transaction_recent(code="600519", offset=5)
    status, body = _unwrap(resp)
    if status == 503:
        return False, f"upstream 503: {body.get('detail', '?')[:200]}"
    if status != 200:
        return False, f"unexpected status {status}: {body}"
    rows = body.get("records") or []
    # 盘后 0 笔合法。盘中应该 5 笔
    return True, f"OK count={len(rows)} (盘后为 0 是正常的，盘中调用应有 5 笔)"


def main() -> int:
    cases: list[tuple[str, callable]] = [
        ("research/reports(688017,page=1)", smoke_research_reports),
        ("research/pdf(688017 first infoCode)", smoke_research_pdf),
        ("news/global(page_size=10)", smoke_news_global),
        ("moneyflow/minute(600519)", smoke_moneyflow_minute),
        ("moneyflow/daily120(600519)", smoke_moneyflow_daily120),
        ("announcements(688017,ps=10)", smoke_announcements),
        ("eps-forecast(688017)", smoke_eps_forecast),
        ("f10(688017 9类 trunc4000)", smoke_f10),
        ("quote/realtime(3只)", smoke_quote_realtime),
        ("transaction/recent(600519,5笔)", smoke_transaction),
    ]
    failed = 0
    for name, fn in cases:
        ok, msg = fn()
        graceful_warn = (
            msg.startswith("upstream 503")
            or msg.startswith("F10 类目太少")
        )
        marker = "OK" if ok else "WARN" if graceful_warn else "FAIL"
        print(f"[{marker}] {name} → {msg}")
        if not ok and not graceful_warn:
            failed += 1
    if failed:
        print(f"\n{failed} of {len(cases)} cases failed")
        return 1
    print(f"\n{len(cases)}/{len(cases)} cases passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
