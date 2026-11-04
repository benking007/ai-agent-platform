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
    '<svg><image href="https://evil.test"></image></svg>'])
def test_forbidden_html(injection):
    with pytest.raises(mv.MicroPolicyError): mv.validate_package({'manifest.json':json.dumps(MANIFEST),'index.html':HTML.replace('</body>',injection+'</body>')})

def test_assertions_not_code():
    for bad in ([{'selector':'body','javascript':'process.exit()'}],[{'selector':'x','max_count':True}],[{'selector':'x'}]*21):
        with pytest.raises(mv.MicroPolicyError): mv.validate_assertions(bad)

def test_audit_no_content(tmp_path):
    events=[];ws=mt.MicroWorkspace(tmp_path/'run',run_id='r',audit=events.append)
    assert call(ws,'invstbot_write_file',path='index.html',content='private body')['ok']
    assert events[0]['run_id']=='r' and 'path_hash' in events[0]
    assert 'private body' not in json.dumps(events) and str(tmp_path) not in json.dumps(events)

def test_real_browser(workspace):
    if os.getenv('MICRO_BROWSER_INTEGRATION')!='1': pytest.skip('opt-in real sandboxed Chromium integration')
    smoke=call(workspace,'invstbot_test',assertions=[{'selector':'#price','text_contains':'40.10'}])
    assert smoke['ok'],smoke
    qa=call(workspace,'invstbot_visual_qa');assert qa['ok'],qa
    assert [c['viewport'] for c in qa['checks']]==[960,360]
    assert workspace.assert_green()['fingerprint']==workspace.fingerprint()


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
