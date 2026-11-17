"""Real browser scenarios and inherited, fingerprint-bound product acceptance."""
import asyncio
import copy
import json
import os

import pytest

from app import micro_research_tools as tools
from app import micro_research_validation as validation
from app.micro_research_requirements import merge_acceptance, normalize_requirements

MANIFEST = {"schema_version": 1, "title": "行情", "summary": "公开行情", "entry": "index.html", "layout": "adaptive", "permissions": ["quote"]}
HTML = '''<!doctype html><html><head><title>行情</title></head><body><h1>行情面板</h1>
<label for="symbol">代码</label><input id="symbol" value="600036">
<label for="market">市场</label><select id="market"><option>CN</option><option>US</option><option>HK</option></select>
<button id="refresh">刷新</button><p id="state">加载中</p><p id="price">—</p><p id="identity"></p>
<button id="sort">升序排序</button><ul id="rows"><li data-value="3">3</li><li data-value="1">1</li><li data-value="2">2</li></ul>
<script>
const state=document.querySelector('#state'),price=document.querySelector('#price');
async function refresh(){state.textContent='加载中';try{
const result=await invstbotMicro.quote({symbol:document.querySelector('#symbol').value,market:document.querySelector('#market').value});
if(result.quote==null||result.quote.price==null){state.textContent='暂无数据';price.textContent='—';}
else{state.textContent='已更新';price.textContent=Number(result.quote.price).toFixed(2);document.querySelector('#identity').textContent=result.instrument.symbol+' '+result.instrument.market;}
}catch(error){state.textContent='请求失败，请重试';price.textContent='—';}}
document.querySelector('#refresh').addEventListener('click',refresh);
document.querySelector('#sort').addEventListener('click',()=>{const rows=[...document.querySelectorAll('#rows li')];rows.sort((a,b)=>Number(a.dataset.value)-Number(b.dataset.value));document.querySelector('#rows').replaceChildren(...rows);});refresh();
</script></body></html>'''


def request(symbol="600036", market="CN", count=1):
    return {"kind": "request", "method": "quote", "params": {"symbol": symbol, "market": market}, "min_count": count}


def bound(symbol="600036", market="CN", field="quote.price", selector="#price"):
    row = {"kind": "data_value", "method": "quote", "params": {"symbol": symbol, "market": market}, "field": field, "selector": selector}
    if field == "quote.price": row["decimals"] = 2
    return row


def case(identifier, scenario, checks, actions=None):
    return {"id": identifier, "function_id": "quotes", "description": identifier, "scenario": scenario,
            "actions": actions or [], "checks": checks}


def requirements():
    cases = [
        case("refresh", "normal", [request(count=2), bound()], [{"action": "click", "selector": "#refresh"}]),
        case("identity", "normal", [request("AAPL", "US"), bound("AAPL", "US"), bound("AAPL", "US", "instrument.symbol", "#identity")], [
            {"action": "fill", "selector": "#symbol", "value": "AAPL"}, {"action": "select", "selector": "#market", "value": "US"},
            {"action": "click", "selector": "#refresh"}]),
        case("sort", "normal", [request(), {"kind": "ordered", "selector": "#rows li", "attribute": "data-value", "order": "asc"}],
             [{"action": "click", "selector": "#sort"}]),
    ]
    for scenario in ("empty", "missing", "upstream_error"):
        cases.append(case(scenario, scenario, [request(), {"kind": "text", "selector": "#state", "text_contains": "请求失败" if scenario == "upstream_error" else "暂无数据"},
            {"kind": "text", "selector": "#price", "text_contains": "—"}]))
    cases.append(case("slow", "slow", [{"kind": "text", "phase": "initial", "selector": "#state", "text_contains": "加载中"}, request(), bound()]))
    return normalize_requirements({"schema_version": 1, "goal": "查询和刷新股票行情", "functions": [{"id": "quotes", "description": "行情查询、刷新和排序"}],
        "data_needs": [{"id": "quote_data", "kind": "stock_quote", "description": "公开股票行情"}], "acceptance": cases}, original_request="查询、刷新行情并排序")


def workspace(tmp_path, html=HTML, **kwargs):
    ws = tools.MicroWorkspace(tmp_path / "run", requirements=requirements(), **kwargs)
    asyncio.run(ws.execute("invstbot_write_file", {"path": "manifest.json", "content": json.dumps(MANIFEST)}))
    asyncio.run(ws.execute("invstbot_write_file", {"path": "index.html", "content": html}))
    return ws


def test_no_spec_is_unverified_and_green_report_cannot_omit_business(tmp_path, monkeypatch):
    ws = workspace(tmp_path)
    async def smoke(*_args, **_kwargs): return {"ok": True, "errors": []}
    monkeypatch.setattr(tools, "run_browser_check", smoke)
    asyncio.run(ws.execute("invstbot_test", {})); asyncio.run(ws.execute("invstbot_visual_qa", {}))
    with pytest.raises(validation.MicroPolicyError, match="business_acceptance_not_green"):
        ws.assert_green()
    assert tools.MicroWorkspace(tmp_path / "empty").snapshot_fingerprint()


def test_business_evidence_is_byte_bound_and_inherited(tmp_path, monkeypatch):
    base = merge_acceptance(None, requirements())
    ws = workspace(tmp_path, base_acceptance=base)
    async def runner(*_args, **kwargs):
        return {"ok": True, "results": [{"id": row["id"], "scenario": row["scenario"], "status": "passed", "errors": []} for row in kwargs["suite"]["cases"]], "errors": []}
    async def smoke(*_args, **_kwargs): return {"ok": True, "errors": []}
    monkeypatch.setattr(tools, "run_business_acceptance", runner)
    monkeypatch.setattr(tools, "run_browser_check", smoke)
    asyncio.run(ws.execute("invstbot_test", {})); asyncio.run(ws.execute("invstbot_visual_qa", {}))
    report = asyncio.run(ws.run_business_acceptance())
    assert report["ok"] and report["suite"] == base
    persisted = ws.assert_green()
    assert persisted["acceptance_suite"] == base
    assert tools.MicroWorkspace(ws.root, base_acceptance=base).assert_green(persisted)["status"] == "passed"
    asyncio.run(ws.execute("invstbot_edit_file", {"path": "index.html", "old_text": "行情面板", "new_text": "新行情面板"}))
    with pytest.raises(validation.MicroPolicyError): ws.assert_green(persisted)


def test_source_receipts_require_successful_read_only_data(tmp_path):
    ws = workspace(tmp_path)
    ws.record_source_verification("web_read", {"url": "https://example.com"}, {"text": "public text", "read_only": True})
    assert len(ws._verified_sources) == 1
    assert "public text" not in json.dumps(ws._verified_sources)
    ws.record_source_verification("mcp_read", {"server": "a", "tool": "read"}, {"server": "b", "tool": "read", "read_only": True, "content": []})
    ws.record_source_verification("web_read", {"url": "https://bad.example"}, {"text": "" , "read_only": True})
    assert len(ws._verified_sources) == 1


def test_parent_rejects_runner_claiming_success_with_unverified_observed_source(tmp_path, monkeypatch):
    ws = workspace(tmp_path)
    async def runner(*_args, **kwargs):
        assert kwargs["verified_sources"] == []
        return {"ok": True, "errors": [], "results": [], "observed_sources": [
            {"method": "web_read", "source": {"url": "https://not-probed.example/"}}]}
    monkeypatch.setattr(tools, "run_business_acceptance", runner)
    report = asyncio.run(ws.run_business_acceptance())
    assert not report["ok"] and report["status"] == "failed"
    assert "external_source_not_verified" in report["errors"]


def test_cancellation_kills_browser_worker_process_group(monkeypatch):
    import signal
    events = []
    class Process:
        pid = 123456789
        returncode = None
        async def communicate(self, _payload):
            started.set()
            await asyncio.Event().wait()
        async def wait(self):
            events.append("wait")
            self.returncode = -9
    async def create(*_args, **_kwargs):
        return Process()
    monkeypatch.setattr(validation.asyncio, "create_subprocess_exec", create)
    monkeypatch.setattr(validation.os, "killpg", lambda pid, sig: events.append((pid, sig)))
    async def run():
        nonlocal started
        started = asyncio.Event()
        task = asyncio.create_task(validation.run_business_acceptance(HTML, suite=merge_acceptance(None, requirements()), permissions=["quote"]))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    started = None
    asyncio.run(run())
    assert events == [(123456789, signal.SIGKILL), "wait"]


def test_replanning_cannot_drop_cases_functions_or_unsupported_needs(tmp_path):
    initial = requirements()
    initial["data_needs"].append({"id": "unsupported_funds", "kind": "fund", "description": "基金净值"})
    initial = normalize_requirements(initial, original_request=initial["original_request"])
    ws = tools.MicroWorkspace(tmp_path / "run", requirements=initial)
    later = requirements()
    later["acceptance"] = [later["acceptance"][0]]
    ws.set_requirements(later)
    assert len(ws.acceptance_suite["cases"]) == len(initial["acceptance"])
    assert any(row["id"] == "unsupported_funds" for row in ws.requirements["data_needs"])
    assert ws.requirements["data_needs"][-1]["status"] == "unsupported"
    changed = requirements()
    changed["acceptance"][0]["checks"] = [{"kind": "visible", "selector": "h1", "visible": True}]
    with pytest.raises(ValueError, match="cannot_be_replaced"):
        ws.set_requirements(changed)


def test_oversized_plan_is_rejected_before_mutating_workspace_contract(tmp_path):
    ws = tools.MicroWorkspace(tmp_path / "run", requirements=requirements())
    before = ws.requirements
    additional = requirements()
    huge = {"kind": "request", "method": "mcp_read", "params": {"server": "approved", "tool": "read", "arguments": {"query": "x" * 3400}}}
    additional["acceptance"] = [case("big_one", "normal", [huge] * 8), case("big_two", "normal", [huge] * 8)]
    with pytest.raises(ValueError, match="requirement_plan_too_large"):
        ws.set_requirements(additional)
    assert ws.requirements == before
    changed = requirements()
    changed["functions"][0]["description"] = "省略原有功能"
    with pytest.raises(ValueError, match="cannot_be_replaced"):
        ws.set_requirements(changed)


def require_browser():
    if os.getenv("MICRO_BROWSER_INTEGRATION") != "1":
        pytest.skip("opt-in real sandboxed Chromium integration")


def test_real_multiscenario_identity_refresh_sort_and_loading(tmp_path):
    require_browser()
    ws = workspace(tmp_path)
    report = asyncio.run(ws.run_business_acceptance())
    assert report["ok"], report
    assert {row["scenario"] for row in report["results"]} == {"normal", "empty", "missing", "upstream_error", "slow"}


@pytest.mark.parametrize("broken,expected", [
    (HTML.replace("Number(result.quote.price).toFixed(2)", "'40.10'"), "displayed_data_does_not_match_request"),
    (HTML.replace("Number(a.dataset.value)-Number(b.dataset.value)", "Number(b.dataset.value)-Number(a.dataset.value)"), "business_order_incorrect"),
    (HTML.replace("price.textContent='—'", "price.textContent='0'"), "assertion_text:#price"),
    (HTML.replace("document.querySelector('#symbol').value", "'600036'"), "data_request_not_observed"),
])
def test_real_browser_rejects_business_regressions(tmp_path, broken, expected):
    require_browser()
    report = asyncio.run(workspace(tmp_path, broken).run_business_acceptance())
    assert not report["ok"]
    assert expected in json.dumps(report), report


@pytest.mark.parametrize("method,source,unverified", [
    ("web_read", {"url": "https://example.com/approved"}, {"url": "https://example.com/not-probed"}),
    ("mcp_read", {"server": "approved", "tool": "read", "arguments": {}}, {"server": "other", "tool": "read", "arguments": {}}),
    ("mcp_read", {"server": "approved", "tool": "read", "arguments": {"symbol": "AAPL"}},
        {"server": "approved", "tool": "read", "arguments": {"symbol": "MSFT"}}),
])
def test_real_browser_rejects_unprobed_external_requests_even_if_the_declared_case_passes(method, source, unverified):
    require_browser()
    evidence = {"method": method, "source": source, "result_fingerprint": "a" * 64, "scope": "read_only_source"}
    def html(params):
        requests = [{"method": method, "params": source}, {"method": method, "params": params}]
        return '<!doctype html><html><head><title>来源测试</title></head><body><h1>来源</h1><p id="state">loading</p><script>' + (
            'Promise.all(' + json.dumps(requests) + '.map(row=>invstbotMicro.request(row.method,row.params)))'
            '.then(()=>document.querySelector("#state").textContent="done");</script></body></html>')
    suite = merge_acceptance(None, normalize_requirements({"schema_version": 1, "goal": "来源测试",
        "functions": [{"id": "quotes", "description": "来源"}], "data_needs": [], "acceptance": [
            case("source_check", "normal", [{"kind": "request", "method": method, "params": source},
                {"kind": "text", "selector": "#state", "text_contains": "done"}])]}, original_request="读取已验证来源"))
    report = asyncio.run(validation.run_business_acceptance(html(source), suite=suite, permissions=[method], verified_sources=[evidence]))
    assert report["ok"], report
    report = asyncio.run(validation.run_business_acceptance(html(unverified), suite=suite, permissions=[method], verified_sources=[evidence]))
    assert not report["ok"] and "external_source_not_verified" in json.dumps(report), report


def test_real_browser_mcp_catalog_discovery_is_not_a_source_receipt():
    require_browser()
    html = '<!doctype html><html><head><title>目录</title></head><body><h1>目录</h1><p id="state">loading</p><script>' + (
        'invstbotMicro.mcp({action:"list"}).then(()=>document.querySelector("#state").textContent="done");</script></body></html>')
    suite = {"schema_version": 1, "cases": [case("catalog", "normal", [{"kind": "request", "method": "mcp_read", "params": {"action": "list"}},
        {"kind": "text", "selector": "#state", "text_contains": "done"}])]}
    report = asyncio.run(validation.run_business_acceptance(html, suite=suite, permissions=["mcp_read"], verified_sources=[]))
    assert report["ok"] and not report["observed_sources"], report
