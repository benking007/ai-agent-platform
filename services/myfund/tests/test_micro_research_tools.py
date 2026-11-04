"""Run isolation, no shell execution, and content-bound publication evidence."""
import asyncio
import json
import os
import pytest
from app import micro_research_tools as mt
from app import micro_research_validation as mv

MANIFEST = {"schema_version":1,"title":"行情面板","summary":"公开行情","entry":"index.html","layout":{"mode":"adaptive"},"permissions":["quote","basic_analysis"]}
HTML = '''<!doctype html><html lang="zh"><head><title>行情面板</title><style>
body{margin:0;padding:20px;font:16px Georgia,serif;background:white;box-sizing:border-box}
button{min-height:40px;background:#F31549;color:white;border:0;border-radius:12px;padding:8px 20px}
</style></head><body><h1>行情面板</h1><p id="price">等待加载</p>
<button data-primary id="refresh">刷新行情</button><script>
async function refresh(){const q=await invstbotMicro.quote({symbol:'600036',market:'CN'});document.querySelector('#price').textContent=Number(q.quote.price).toFixed(2)}
document.querySelector('#refresh').addEventListener('click',refresh);refresh();</script></body></html>'''
REFRESH_CHECK = {"selector": "#price", "text_contains": "40.10",
                 "after": {"action": "click", "selector": "#refresh"}}

def call(ws,name,**args): return asyncio.run(ws.execute(name,args))
@pytest.fixture
def workspace(tmp_path):
    ws=mt.MicroWorkspace(tmp_path/'run',run_id='test-run')
    assert call(ws,'invstbot_write_file',path='manifest.json',content=json.dumps(MANIFEST))["ok"]
    assert call(ws,'invstbot_write_file',path='index.html',content=HTML)["ok"]
    return ws

@pytest.mark.parametrize('path',['/tmp/a','../index.html','.env','config.py','nested/index.html','C:\\index.html','index.html\x00','./index.html'])
def test_exact_paths(workspace,path):
    result=call(workspace,'invstbot_write_file',path=path,content='secret')
    assert not result['ok'] and result['policy_reason']=='path_not_in_run_artifact_allowlist'

@pytest.mark.parametrize('command',["python -c 'print(1)'",'node index.html','curl https://example.com','ls; pwd','ls | cat','cat $(pwd)','cat `pwd`','cat < index.html','env','touch index.html','rm index.html','cat /etc/passwd','grep -R x','test\nwhoami','ls && pwd'])
def test_bash_is_not_shell(workspace,command): assert not call(workspace,'invstbot_bash',command=command)['ok']

def test_restricted_commands(workspace):
    assert call(workspace,'invstbot_bash',command='pwd')=={'ok':True,'stdout':'.\n'}
    assert call(workspace,'invstbot_bash',command='ls')['stdout']=='index.html\nmanifest.json\n'
    assert json.loads(call(workspace,'invstbot_bash',command='cat manifest.json')['stdout'])['title']=='行情面板'
    assert call(workspace,'invstbot_bash',command='grep refresh index.html')['matches']

def test_read_file_uses_exact_unicode_offsets_and_bounded_pages(workspace):
    text = '甲😀\r\n' * 2001
    assert call(workspace, 'invstbot_write_file', path='index.html', content=text)['ok']
    first = call(workspace, 'invstbot_read_file', path='index.html', limit=8000)
    assert first == {'ok': True, 'path': 'index.html', 'offset': 0, 'content': text[:8000],
                     'total_chars': len(text), 'next_offset': 8000, 'truncated': True}
    last = call(workspace, 'invstbot_read_file', path='index.html', offset=first['next_offset'])
    assert last['content'] == text[8000:] and last['next_offset'] is None
    for args in ({'offset': -1}, {'offset': True}, {'offset': len(text) + 1}, {'limit': 8001}, {'limit': 0}):
        assert not call(workspace, 'invstbot_read_file', path='index.html', **args)['ok']

def test_saved_artifact_requires_inspection_plan_and_local_edits(tmp_path):
    ws = mt.MicroWorkspace(tmp_path / 'saved', edit_only=True)
    ws.install_saved_package({'manifest.json': json.dumps(MANIFEST), 'index.html': HTML})
    tool_names = {schema['function']['name'] for schema in mt.MicroWorkspace.schemas(edit_only=True)}
    assert {'invstbot_read_file', 'invstbot_plan_edit'} <= tool_names and 'invstbot_write_file' not in tool_names
    assert 'invstbot_plan_edit' not in {schema['function']['name'] for schema in mt.MicroWorkspace.schemas()}
    assert call(ws, 'invstbot_write_file', path='index.html', content=HTML)['policy_reason'] == 'full_write_disabled_for_saved_artifact'

    plan = {'diagnosis': '现有页面需要调整加载和刷新文案。', 'steps': ['调整加载文案', '调整刷新按钮文案']}
    assert call(mt.MicroWorkspace(tmp_path / 'new'), 'invstbot_plan_edit', **plan)['policy_reason'] == 'unknown_micro_tool'
    assert ws.edit_plan is None and not ws.edit_inspected
    assert call(ws, 'invstbot_plan_edit', **plan)['policy_reason'] == 'inspect_saved_files_before_plan'
    assert call(ws, 'invstbot_read_file', path='manifest.json')['ok']
    assert call(ws, 'invstbot_read_file', path='index.html', offset=len(HTML))['content'] == ''
    assert call(ws, 'invstbot_bash', command='grep 等待加载 index.html')['matches']
    assert call(ws, 'invstbot_plan_edit', **plan)['policy_reason'] == 'inspect_saved_files_before_plan'
    assert not ws.edit_inspected

    def edit(old, new):
        return call(ws, 'invstbot_edit_file', path='index.html', old_text=old, new_text=new)

    assert edit('等待加载', '正在加载')['policy_reason'] == 'plan_required_before_local_edit'
    assert call(ws, 'invstbot_bash', command='cat index.html')['ok']
    assert ws.edit_inspected and ws.edit_plan is None
    for invalid in ({'diagnosis': ' '}, {'steps': []}, {'steps': ['x'] * 9}, {'steps': ['x' * 401]}):
        result = call(ws, 'invstbot_plan_edit', **{**plan, **invalid})
        assert result['policy_reason'] == 'invalid_edit_plan'
    assert edit('等待加载', '正在加载')['policy_reason'] == 'plan_required_before_local_edit'
    assert call(ws, 'invstbot_plan_edit', **plan) == {'ok': True, 'plan_accepted': True}
    assert ws.edit_plan == plan
    assert edit(HTML, '<p>rewritten</p>')['policy_reason'] == 'localized_edit_required'
    body = HTML[HTML.index('<body>'):HTML.index('</body>') + len('</body>')]
    assert edit(body, '<body>rewritten</body>')['policy_reason'] == 'localized_edit_required'
    assert edit('等待加载', 'x' * 8001)['policy_reason'] == 'localized_edit_required'
    assert edit('等待加载', '正在加载')['ok']
    assert ws.edit_plan == plan
    revised = {'diagnosis': '加载文案已调整，剩余刷新按钮。', 'steps': ['调整刷新按钮文案']}
    assert call(ws, 'invstbot_plan_edit', **revised)['ok']
    assert ws.edit_plan == revised
    assert edit('刷新行情', '更新行情')['policy_reason'] == 'read_target_before_local_edit'
    assert call(ws, 'invstbot_bash', command='cat index.html')['ok']
    assert edit('刷新行情', '更新行情')['ok']
    assert (ws.root / 'index.html').read_text() == HTML.replace('等待加载', '正在加载').replace('刷新行情', '更新行情')
    assert (ws.root / 'manifest.json').read_text() == json.dumps(MANIFEST)

def test_symlink_and_hardlink(workspace,tmp_path):
    outside=tmp_path/'secret';outside.write_text('private')
    target=workspace.root/'index.html';target.unlink();target.symlink_to(outside)
    assert not call(workspace,'invstbot_bash',command='cat index.html')['ok']
    assert not call(workspace,'invstbot_write_file',path='index.html',content=HTML)['ok']
    target.unlink();os.link(outside,target)
    assert not call(workspace,'invstbot_bash',command='cat index.html')['ok']
    assert outside.read_text()=='private'

def test_symlink_root(tmp_path):
    target=tmp_path/'target';target.mkdir();link=tmp_path/'link';link.symlink_to(target)
    with pytest.raises(mv.MicroPolicyError): mt.MicroWorkspace(link)

def test_root_replacement(workspace):
    workspace.root.rename(workspace.root.with_name('moved'));workspace.root.mkdir()
    assert not call(workspace,'invstbot_bash',command='ls')['ok']

def test_quotas_binary_extra_file_and_edit(workspace):
    assert not call(workspace,'invstbot_write_file',path='index.html',content='x'*(mv.MAX_FILE_BYTES+1))['ok']
    assert not call(workspace,'invstbot_write_file',path='index.html',content='abc\x00xyz')['ok']
    assert not call(workspace,'invstbot_edit_file',path='index.html',old_text='',new_text='a')['ok']
    assert not call(workspace,'invstbot_edit_file',path='index.html',old_text='行情面板',new_text='new')['ok']
    (workspace.root/'.env').write_text('private')
    assert not call(workspace,'invstbot_bash',command='ls')['ok']

def test_green_bound_to_snapshot(workspace,monkeypatch):
    async def browser(html,**kw): return {'ok':True,'errors':[]}
    monkeypatch.setattr(mt,'run_browser_check',browser)
    assert call(workspace,'invstbot_test')['ok']
    with pytest.raises(mv.MicroPolicyError): workspace.assert_green()
    assert call(workspace,'invstbot_visual_qa')['ok']
    report=workspace.assert_green();snapshot=workspace.read_package()
    assert report['fingerprint']==snapshot['fingerprint']
    assert mt.MicroWorkspace(workspace.root).assert_green(report)['status']=='passed'
    call(workspace,'invstbot_edit_file',path='index.html',old_text='等待加载',new_text='加载中')
    with pytest.raises(mv.MicroPolicyError): workspace.assert_green(report)

def test_change_during_check(workspace,monkeypatch):
    async def browser(html,**kw):
        (workspace.root/'index.html').write_text(HTML.replace('等待加载','变更'))
        return {'ok':True,'errors':[]}
    monkeypatch.setattr(mt,'run_browser_check',browser)
    result=call(workspace,'invstbot_test')
    assert not result['ok'] and result['errors']==['artifact_changed_during_test']

def test_smoke_rerun_keeps_failed_assertions_for_same_artifact(workspace, monkeypatch):
    seen = []
    async def browser(html, **kwargs):
        assertions = kwargs['assertions']
        seen.append(assertions)
        missing = any(row['selector'] == '#missing' for row in assertions)
        return {'ok': not missing, 'errors': ['assertion_count:#missing'] if missing else []}
    monkeypatch.setattr(mt, 'run_browser_check', browser)
    missing = {'selector': '#missing'}
    assert not call(workspace, 'invstbot_test', assertions=[missing])['ok']
    assert not call(workspace, 'invstbot_test', assertions=[{'selector': 'h1'}])['ok']
    assert call(workspace, 'invstbot_write_file', path='index.html', content=HTML)['ok']
    assert not call(workspace, 'invstbot_test')['ok']
    assert seen[-1] == [missing, {'selector': 'h1'}]
    assert call(workspace, 'invstbot_visual_qa')['ok']
    with pytest.raises(mv.MicroPolicyError):
        workspace.assert_green()

@pytest.mark.parametrize('interactive', [False, True])
def test_assertion_quota_failure_cannot_be_cleared_by_smoke_rerun(workspace, monkeypatch, interactive):
    async def browser(html, **kwargs):
        return {'ok': True, 'errors': []}
    monkeypatch.setattr(mt, 'run_browser_check', browser)
    def assertion(index):
        result = {'selector': f'.item{index}'}
        if interactive:
            result.update(visible=True, after={'action': 'click', 'selector': f'.button{index}'})
        return result

    limit = mv.MAX_ACTION_ASSERTIONS if interactive else 20
    assert call(workspace, 'invstbot_test', assertions=[assertion(i) for i in range(limit)])['ok']
    assert call(workspace, 'invstbot_test', assertions=[assertion(0)])['ok']
    assert call(workspace, 'invstbot_test', assertions=[assertion(limit)])['errors'] == ['assertion_quota_exceeded']
    assert call(workspace, 'invstbot_test')['errors'] == ['assertion_quota_exceeded']
    assert call(workspace, 'invstbot_visual_qa')['ok']
    with pytest.raises(mv.MicroPolicyError):
        workspace.assert_green()

def test_missing_browser_fails(workspace,monkeypatch):
    async def browser(html,**kw): return {'ok':False,'errors':['browser_runner_unavailable']}
    monkeypatch.setattr(mt,'run_browser_check',browser)
    assert not call(workspace,'invstbot_test')['ok']
    assert not call(workspace,'invstbot_visual_qa')['ok']
    with pytest.raises(mv.MicroPolicyError): workspace.assert_green()

@pytest.mark.parametrize('bad',[
    {**MANIFEST,'permissions':['holdings']},{**MANIFEST,'owner_user_id':'other'},{**MANIFEST,'app_id':'fake'},
    {**MANIFEST,'self_test':{'status':'passed'}},{**MANIFEST,'schema_version':True},
    {**MANIFEST,'entry':'../index.html'},{**MANIFEST,'layout':{'mode':'fixed'}},{**MANIFEST,'permissions':['quote','quote']}])
def test_manifest_authority(bad):
    with pytest.raises(mv.MicroPolicyError): mv.validate_package({'manifest.json':json.dumps(bad),'index.html':HTML})

def test_duplicate_manifest_keys():
    raw=json.dumps(MANIFEST).replace('"schema_version": 1','"schema_version": 1, "schema_version": 1')
    with pytest.raises(mv.MicroPolicyError,match='duplicate_manifest_key'): mv.validate_package({'manifest.json':raw,'index.html':HTML})

@pytest.mark.parametrize('injection',[
    '<script src="https://evil.test/a.js"></script>','<img src="https://evil.test/x">','<iframe srcdoc="x"></iframe>',
    '<form action="/private"></form>','<a href="javascript:alert(1)">x</a>','<style>@import "https://evil.test/x";</style>',
    '<div style="background:url(https://evil.test)">x</div>','<script>fetch("https://evil.test")</script>',
    '<script>parent.document.body.textContent="x"</script>','<script>eval("alert(1)")</script>',
    '<meta http-equiv="refresh" content="0;url=https://evil.test">','<div onclick="alert(1)">x</div>',
    '<svg><image href="https://evil.test"></image></svg>',
    '<script>new webkitRTCPeerConnection()</script>'])
def test_forbidden_html(injection):
    with pytest.raises(mv.MicroPolicyError): mv.validate_package({'manifest.json':json.dumps(MANIFEST),'index.html':HTML.replace('</body>',injection+'</body>')})

def test_script_limit_matches_frontend_sandbox():
    scripts = '<script>void 0</script>' * mv.MAX_SCRIPT_ELEMENTS
    with pytest.raises(mv.MicroPolicyError, match='script_element_limit_128'):
        mv.validate_package({'manifest.json': json.dumps(MANIFEST), 'index.html': HTML.replace('</body>', scripts + '</body>')})

def test_assertions_not_code():
    for bad in ([{'selector':'body','javascript':'process.exit()'}],[{'selector':'x','max_count':True}],[{'selector':'x'}]*21):
        with pytest.raises(mv.MicroPolicyError): mv.validate_assertions(bad)


def test_assertion_actions_accept_only_bounded_interactions_and_keep_passive_assertions():
    actions = [
        {'selector': '#status', 'visible': False, 'after': {'action': 'click', 'selector': '#close'}},
        {'selector': '#status', 'text_contains': '已清空', 'after': {'action': 'fill', 'selector': '#name', 'value': ''}},
        {'selector': '#rows', 'min_count': 2, 'after': {'action': 'select', 'selector': '#market', 'value': 'CN'}},
        {'selector': '#rows', 'max_count': 0, 'after': {'action': 'press', 'selector': '#filter', 'value': 'Enter'}},
    ]
    assert mv.validate_assertions([{'selector': 'h1'}, *actions]) == [{'selector': 'h1'}, *actions]
    with pytest.raises(mv.MicroPolicyError, match='assertion_action_limit_4'):
        mv.validate_assertions([*actions, actions[0]])


@pytest.mark.parametrize(('condition', 'after', 'error'), [
    ({'visible': True}, {'action': 'hover', 'selector': 'button'}, 'invalid_assertion_action'),
    ({'visible': True}, {'action': 'click', 'selector': 'button', 'javascript': 'click()'}, 'invalid_assertion_action'),
    ({'visible': True}, {'action': 'click', 'selector': ' '}, 'invalid_assertion_action_selector'),
    ({'visible': True}, {'action': 'click', 'selector': 'button', 'value': None}, 'invalid_assertion_action_value'),
    ({'visible': True}, {'action': 'fill', 'selector': 'input'}, 'invalid_assertion_action_value'),
    ({'visible': True}, {'action': 'select', 'selector': 'select', 'value': 'a' * 201}, 'invalid_assertion_action_value'),
    ({'visible': True}, {'action': 'press', 'selector': 'input', 'value': 'Control+Enter'}, 'invalid_assertion_action_value'),
    ({}, {'action': 'click', 'selector': 'button'}, 'assertion_action_postcondition_required'),
    ({'text_contains': ' '}, {'action': 'click', 'selector': 'button'}, 'invalid_assertion_text'),
    ({'min_count': 2, 'max_count': 1}, {'action': 'click', 'selector': 'button'}, 'invalid_assertion_count'),
])
def test_assertion_action_rejects_invalid_payloads(condition, after, error):
    with pytest.raises(mv.MicroPolicyError, match=f'^{error}$'):
        mv.validate_assertions([{'selector': '#status', 'after': after, **condition}])


def test_audit_no_content(tmp_path):
    events=[];ws=mt.MicroWorkspace(tmp_path/'run',run_id='r',audit=events.append)
    assert call(ws,'invstbot_write_file',path='index.html',content='private body')['ok']
    assert events[0]['run_id']=='r' and 'path_hash' in events[0]
    assert 'private body' not in json.dumps(events) and str(tmp_path) not in json.dumps(events)

def test_real_browser(workspace):
    if os.getenv('MICRO_BROWSER_INTEGRATION')!='1': pytest.skip('opt-in real sandboxed Chromium integration')
    smoke=call(workspace,'invstbot_test',assertions=[REFRESH_CHECK])
    assert smoke['ok'],smoke
    qa=call(workspace,'invstbot_visual_qa');assert qa['ok'],qa
    assert [c['viewport'] for c in qa['checks']]==[960,360]
    assert workspace.assert_green()['fingerprint']==workspace.fingerprint()


@pytest.mark.parametrize("handler, expected", [
    ("", "interaction_outcome_unchanged:#refresh"),
    ("""document.querySelector('#refresh').addEventListener('click', () => {throw new Error('refresh broken')});""",
     "browser_console_or_script_error"),
])
def test_real_browser_rejects_broken_refresh_after_successful_initial_load(workspace, handler, expected):
    if os.getenv("MICRO_BROWSER_INTEGRATION") != "1":
        pytest.skip("opt-in real sandboxed Chromium integration")
    html = HTML.replace("document.querySelector('#refresh').addEventListener('click',refresh);", handler)
    assert call(workspace, "invstbot_write_file", path="index.html", content=html)["ok"]
    assert "interaction_assertion_required" in call(workspace, "invstbot_test")["errors"]
    report = call(workspace, "invstbot_test", assertions=[REFRESH_CHECK])
    assert not report["ok"] and expected in report["errors"], report


@pytest.mark.parametrize("change, expected", [
    ('<body style="display:none">', "blank_panel:960"),
    ('<body aria-busy="true">', "loading_did_not_finish:960"),
])
def test_real_browser_rejects_invisible_or_unfinished_panel(workspace, change, expected):
    if os.getenv("MICRO_BROWSER_INTEGRATION") != "1":
        pytest.skip("opt-in real sandboxed Chromium integration")
    html = HTML.replace("<body>", change)
    assert call(workspace, "invstbot_write_file", path="index.html", content=html)["ok"]
    report = call(workspace, "invstbot_visual_qa")
    assert not report["ok"] and expected in report["errors"], report


def test_real_browser_fixture_rejects_concurrent_requests_past_bridge_limit(workspace):
    if os.getenv("MICRO_BROWSER_INTEGRATION") != "1":
        pytest.skip("opt-in real sandboxed Chromium integration")
    html = HTML.replace("refresh();</script>", "Promise.all(Array.from({length:5},refresh));</script>")
    assert call(workspace, "invstbot_write_file", path="index.html", content=html)["ok"]
    report = call(workspace, "invstbot_test", assertions=[REFRESH_CHECK])
    assert not report["ok"] and "micro_data_request_limit" in report["console_errors"], report


def test_package_total_quota(workspace):
    assert call(workspace,'invstbot_write_file',path='index.html',content='x'*200000)['ok']
    assert not call(workspace,'invstbot_write_file',path='manifest.json',content='x'*200000)['ok']


def test_browser_preflight_linux_root_fail_closed(monkeypatch):
    monkeypatch.delenv('MYBOT_MICRO_BROWSER_WS',raising=False)
    monkeypatch.setattr(mv.sys,'platform','linux')
    monkeypatch.setattr(mv.os,'geteuid',lambda:0)
    assert mv.browser_preflight()=={'ok':False,'reason':'chromium_requires_nonroot_sandbox'}


def test_real_browser_error_and_accessibility_gate(workspace):
    if os.getenv('MICRO_BROWSER_INTEGRATION')!='1': pytest.skip('opt-in real sandboxed Chromium integration')
    bad=HTML.replace('<button data-primary id="refresh">刷新行情</button>','<button data-primary id="refresh" aria-label=""></button>')
    bad=bad.replace('refresh();</script>','refresh();throw new Error("deliberate QA failure");</script>')
    assert call(workspace,'invstbot_write_file',path='index.html',content=bad)['ok']
    report=call(workspace,'invstbot_visual_qa')
    assert not report['ok']
    assert 'browser_console_or_script_error' in report['errors']
    assert any(e.startswith('interactive_accessible_name_required:') for e in report['errors'])
    with pytest.raises(mv.MicroPolicyError): workspace.assert_green()


def test_real_browser_enforces_manifest_permissions(workspace):
    if os.getenv('MICRO_BROWSER_INTEGRATION')!='1': pytest.skip('opt-in real sandboxed Chromium integration')
    no_permission={**MANIFEST,'permissions':[]}
    assert call(workspace,'invstbot_write_file',path='manifest.json',content=json.dumps(no_permission))['ok']
    result=call(workspace,'invstbot_test')
    assert not result['ok']
    assert 'browser_console_or_script_error' in result['errors']

def test_real_browser_bridge_validates_params_and_projects_requested_instrument(workspace):
    if os.getenv('MICRO_BROWSER_INTEGRATION') != '1':
        pytest.skip('opt-in real sandboxed Chromium integration')
    alias = HTML.replace("invstbotMicro.quote({symbol:'600036',market:'CN'})", "invstbotMicro.request('basicAnalysis',{symbol:'AAPL',market:'US'})")
    alias = alias.replace('Number(q.quote.price).toFixed(2)', "[q.instrument.symbol,q.instrument.market,q.instrument.currency].join(' ')")
    assert call(workspace, 'invstbot_write_file', path='index.html', content=alias)['ok']
    assert call(workspace, 'invstbot_test', assertions=[{**REFRESH_CHECK, 'text_contains': 'AAPL US USD'}])['ok']
    bad = HTML.replace("symbol:'600036'", 'symbol:[]').replace('refresh();</script>', 'refresh().catch(()=>{});</script>')
    assert call(workspace, 'invstbot_write_file', path='index.html', content=bad)['ok']
    report = call(workspace, 'invstbot_test')
    assert not report['ok'] and 'micro_data_invalid_stock_params' in report['console_errors']

def test_real_browser_hash_policy_preserves_static_scripts_and_denies_dynamic_code(workspace):
    if os.getenv('MICRO_BROWSER_INTEGRATION') != '1':
        pytest.skip('opt-in real sandboxed Chromium integration')
    scripts = """<p id="state">pending</p><script>'use strict';
function strict() { return this === undefined; }
document.querySelector('#state').textContent = strict() ? 'strict' : 'sloppy';
</script><script>document.querySelector('#state').textContent += ' ordered';</script>"""
    html = HTML.replace('</body>', scripts + '</body>').replace('\n', '\r\n')
    assert call(workspace, 'invstbot_write_file', path='index.html', content=html)['ok']
    report = call(workspace, 'invstbot_test', assertions=[{'selector': '#state', 'text_contains': 'strict ordered'}, REFRESH_CHECK])
    assert report['ok'], report
    dynamic = """<script>
const script = document.createElement('script');
script.textContent = "document.querySelector('#state').textContent = 'injected'";
document.body.append(script);
</script>"""
    html = html.replace('</body>', dynamic + '</body>')
    assert call(workspace, 'invstbot_write_file', path='index.html', content=html)['ok']
    report = call(workspace, 'invstbot_test', assertions=[{'selector': '#state', 'text_contains': 'strict ordered'}, REFRESH_CHECK])
    assert not report['ok'] and 'browser_console_or_script_error' in report['errors'], report
    assert not any(error.startswith('assertion_') for error in report['errors']), report


@pytest.mark.parametrize('endpoint',['https://127.0.0.1:9323/','ws://8.8.8.8:9323/','ws://u:p@127.0.0.1:9323/','ws://127.0.0.1:9323/#x','ws://127.0.0.1:9323/?launch-options=%7B%22chromiumSandbox%22%3Afalse%7D'])
def test_browser_worker_endpoint_is_admin_only_and_validated(monkeypatch,endpoint):
    monkeypatch.setenv('MYBOT_MICRO_BROWSER_WS',endpoint)
    with pytest.raises(mv.MicroPolicyError): mv.browser_ws_endpoint()
    assert not mv.browser_preflight()['ok']


def test_remote_browser_native_sandbox_options_and_fresh_context_policy(monkeypatch):
    from types import SimpleNamespace
    calls=[]
    async def connect(endpoint,**kwargs): calls.append((endpoint,kwargs));return 'browser'
    monkeypatch.setenv('MYBOT_MICRO_BROWSER_WS','ws://127.0.0.1:9323/')
    monkeypatch.setattr(mv.sys,'platform','linux');monkeypatch.setattr(mv.os,'geteuid',lambda:0)
    assert asyncio.run(mv.launch_micro_browser(SimpleNamespace(chromium=SimpleNamespace(connect=connect))))=='browser'
    endpoint,kwargs=calls[0]
    options=json.loads(kwargs['headers']['x-playwright-launch-options'])
    assert options['chromiumSandbox'] is True and options['headless'] is True
    assert '--no-sandbox' not in options['args'] and kwargs['timeout']==8000
