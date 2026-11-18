"""Scripted model/browser receipts; these are not live browser acceptance."""
import json

# A package that passes validate_package. Kept here so CI can use it without
# importing tests/test_micro_research_generation.py, which the MySQL suite skips.
MANIFEST = {"schema_version": 1, "title": "公开行情", "summary": "行情观察",
            "entry": "index.html", "layout": "adaptive", "permissions": ["quote"]}
HTML = '''<!doctype html><html lang="zh"><head><title>公开行情</title><style>
body{font:16px Georgia,serif;background:white}button{background:#F31549;color:white;min-height:40px}
</style></head><body><main><h1>公开行情</h1><p id="price">加载中</p><button id="refresh" data-primary>刷新</button></main>
<script>async function refresh(){try{const data=await invstbotMicro.quote({symbol:'600570',market:'CN'});document.querySelector('#price').textContent=Number(data.quote.price).toFixed(2)}catch(e){document.querySelector('#price').textContent='暂不可用'}}document.querySelector('#refresh').addEventListener('click',refresh);refresh()</script></body></html>'''


def requirements_plan():
    cases = []
    for scenario in ("normal", "empty", "missing", "upstream_error", "slow"):
        if scenario in {"normal", "slow"}:
            checks = [{"kind": "data_value", "selector": "#price", "method": "quote", "field": "quote.price",
                       "params": {"symbol": "600570", "market": "CN"}, "decimals": 2}]
            if scenario == "slow":
                checks.insert(0, {"kind": "text", "selector": "#price", "text_contains": "加载中", "phase": "initial"})
        else:
            checks = [{"kind": "request", "method": "quote", "params": {"symbol": "600570", "market": "CN"}, "min_count": 1},
                      {"kind": "text", "selector": "#price", "text_contains": "暂不可用"}]
        cases.append({"id": "price_" + scenario, "function_id": "price", "description": "行情状态 " + scenario,
                      "scenario": scenario, "actions": [], "checks": checks})
    cases.append({"id": "refresh", "function_id": "price", "description": "刷新实际重读行情", "scenario": "normal",
                  "actions": [{"action": "click", "selector": "#refresh"}],
                  "checks": [{"kind": "request", "method": "quote", "params": {"symbol": "600570", "market": "CN"}, "min_count": 2}]})
    return {"schema_version": 1, "goal": "读取公开股票行情并允许刷新",
            "functions": [{"id": "price", "description": "展示价格、处理异常状态并可刷新"}],
            "data_needs": [{"id": "quotes", "kind": "stock_quote", "description": "公开股票行情"}],
            "acceptance": cases}


def plan_call():
    return {"id": "requirements-plan", "type": "function", "function": {
        "name": "invstbot_plan_requirements", "arguments": json.dumps(requirements_plan(), ensure_ascii=False)}}


async def browser_check(*args, **kwargs):
    suite = kwargs.get("acceptance_suite") or kwargs.get("suite")
    if suite is None:
        for arg in args:
            if isinstance(arg, dict) and "cases" in arg:
                suite = arg
                break
    result = {"ok": True, "errors": []}
    if suite is not None:
        result.update(status="passed", scope="deterministic_browser", unverified=[], suite=suite,
                      results=[{"id": case["id"], "scenario": case["scenario"], "status": "passed", "errors": []}
                               for case in suite["cases"]])
    return result


def green_report(fingerprint, original_request="显示600570行情"):
    """Trusted scripted browser receipts for store transaction/API tests only."""
    from app.micro_research_requirements import normalize_requirements
    requirements = normalize_requirements(requirements_plan(), original_request=original_request)
    suite = {"schema_version": 1, "cases": requirements["acceptance"]}
    gate = {"ok": True, "fingerprint": fingerprint}
    business = {**gate, "status": "passed", "scope": "deterministic_browser", "suite": suite,
                "results": [{"id": case["id"], "scenario": case["scenario"], "status": "passed", "errors": []}
                            for case in suite["cases"]], "unverified": [], "errors": []}
    return {"status": "passed", "fingerprint": fingerprint, "test": gate, "visual_qa": gate,
            "requirements": requirements, "acceptance_suite": suite, "business_acceptance": business}
