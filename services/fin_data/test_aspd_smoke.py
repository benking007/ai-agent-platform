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

from aspd_routes import aspd_research_reports
from fastapi.responses import JSONResponse


def _unwrap(resp) -> tuple[int, dict]:
    """路由可能返回 dict（200）或 JSONResponse（4xx/5xx），统一展开。"""
    if isinstance(resp, JSONResponse):
        import json
        body = json.loads(resp.body.decode("utf-8"))
        return resp.status_code, body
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


def main() -> int:
    cases: list[tuple[str, callable]] = [
        ("research/reports(688017,page=1)", smoke_research_reports),
    ]
    failed = 0
    for name, fn in cases:
        ok, msg = fn()
        marker = "OK" if ok else "FAIL"
        print(f"[{marker}] {name} → {msg}")
        if not ok:
            failed += 1
    if failed:
        print(f"\n{failed} of {len(cases)} cases failed")
        return 1
    print(f"\n{len(cases)}/{len(cases)} cases passed")
    return 0


if __name__ == "__main__":
    sys.exit(main())
