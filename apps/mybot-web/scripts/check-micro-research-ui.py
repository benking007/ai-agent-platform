"""Isolated frontend QA. All micro APIs are deterministic fixtures, not live data."""
import json, os
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from playwright.sync_api import sync_playwright, expect
BASE=os.environ.get('BASE_URL', 'http://127.0.0.1:5191').rstrip('/')
OUT=Path(os.environ.get('OUT_DIR', '/tmp/mybot-micro-qa'))
OUT.mkdir(parents=True, exist_ok=True)
state={'app':None,'polls':0,'calls':[],'share':False,'error':None,'instruction':'','history':[],'history_error':True}
app_id='a'*32; run_id='b'*32
initial_prompt='比较银行的股价和估值，支持刷新数据。'
edit_prompt='在现有面板上增加市净率说明。\n保留股票切换和行情刷新。'
edit_summary='增加市净率说明，保留现有交互。'
saved_at='2026-11-04T06:10:00+00:00'
runtime={'app_id':app_id,'version':1,'title':'银行研究 · MOCK QA','manifest':{'permissions':['quote']},'html':'''<!doctype html><html><head><style>body{margin:0;padding:26px;font-family:"Songti SC",Georgia,serif;color:#151719}main{max-width:640px;margin:auto}h1{font-size:26px}button{background:#F31549;color:white;border:0;border-radius:24px;padding:12px 22px;font:inherit}#value{font-size:32px;padding:24px 0}</style></head><body><main><h1>银行研究 · MOCK QA</h1><p>这是一份浏览器交互测试夹具，不是真实行情。</p><div id="value">加载中</div><button id="refresh">刷新行情</button></main><script>async function load(){try{const result=await invstbotMicro.quote({symbol:'600036',market:'CN'});document.getElementById('value').textContent=result.quote.price.toFixed(2)}catch{document.getElementById('value').textContent='数据暂不可用'}}document.getElementById('refresh').onclick=load;load()</script></body></html>'''}

def handler(route):
    req=route.request
    url=urlsplit(req.url)
    path, method=url.path, req.method
    if url.netloc != urlsplit(BASE).netloc or not path.startswith(('/api/mybot/micro-apps','/api/public/micro-apps/')):
        route.fulfill(status=404, json={'detail':'Outside the micro-research fixture'})
        return
    body=req.post_data_json if req.post_data else {}
    query=parse_qs(url.query)
    state['calls'].append({'path':path,'method':method,'body':body,'query':query,'auth':req.headers.get('authorization')})
    if path=='/api/mybot/micro-apps' and method=='GET': data={'items':[state['app']] if state['app'] else []}
    elif path=='/api/mybot/micro-apps' and method=='POST':
        state['app']={'id':app_id,'app_id':app_id,'title':'银行研究 · MOCK QA','summary':'浏览器验收夹具，展示行情和自测状态。','prompt':body['prompt'],'bot_id':body.get('bot_id'),'status':'draft','latest_version':0,'latest_run':None}
        data=state['app']
    elif path.endswith('/generate'):
        assert set(body) in ({'prompt'}, {'instruction'}), body
        state['polls']=0
        text=body.get('prompt') or body.get('instruction') or ''
        state['instruction']=text
        state['error']={'FAIL_FIXTURE':'self_test_failed','NO_CHANGES_FIXTURE':'no_changes'}.get(text.split(':', 1)[0])
        if 'prompt' in body: state['app']['prompt']=body['prompt']
        progress=[{'stage':'prepare','message':'准备继续修改','mode':'continue','base_version':state['app'].get('latest_version') or 1}] if 'instruction' in body else []
        state['app']['latest_run']={'id':run_id,'status':'queued','progress':progress}
        data={'run':state['app']['latest_run']}
    elif '/runs/' in path:
        state['polls']+=1
        prepare=state['app']['latest_run']['progress'][:1]
        prepare=[step for step in prepare if step.get('stage')=='prepare']
        if prepare and state['polls']>=2:
            prepare[0]['edit_plan']={'diagnosis':'现有行情区域可以继续使用。','steps':['定位指标说明','添加市净率说明']}
        if not prepare and not state['app'].get('latest_version') and state['polls']==1:
            data={'run':{'id':run_id,'status':'running','progress':[{'stage':'refining','message':'正在理解并整理需求'}]}}
            route.fulfill(status=200,json=data)
            return
        state['app']['latest_run']={'id':run_id,'status':'passed' if state['polls']>=2 else 'running','progress':prepare+[{'stage':'generating','step':1,'message':'正在生成应用'},{'stage':'testing','message':'正在检查应用与交互'}],'self_test':{'test':{'ok':True},'visual_qa':{'ok':True}},'billing':{'status':'charged','points':2}}
        if state['error']:
            state['app']['latest_run'].update(status='failed',error=state['error'],billing={'status':'refunded','points':2,'refunded_points':2,'net_points':0})
        data={'run':state['app']['latest_run']}
    elif path.endswith('/save'):
        assert state['app']['latest_run']['status']=='passed'
        state['app']['latest_version']=int(state['app'].get('latest_version') or 0)+1
        version=state['app']['latest_version']
        modified=state['app']['latest_run']['progress'][0].get('mode')=='continue'
        state['history'].insert(0, {
            'version':version,
            'base_version':version-1 if modified else None,
            'kind':'continue' if modified else 'create',
            'instruction':state['instruction'],
            'saved_at':saved_at,
            'summary':edit_summary if modified else None,
            'changed_files':['index.html'] if modified else ['index.html','manifest.json'],
        })
        state['app']['status']='ready';state['app']['latest_run']['status']='published'
        data=state['app']
    elif path==f'/api/mybot/micro-apps/{app_id}/history' and method=='GET':
        assert req.headers.get('authorization')=='Bearer demo-token'
        if state['history_error']:
            state['history_error']=False
            route.fulfill(status=500, json={'detail':'History fixture unavailable'})
            return
        before_version=int(query.get('before_version',[state['app']['latest_version']+1])[0])
        entries=[row for row in state['history'] if row['version']<before_version]
        # Serve short fixture pages to exercise the cursor with two saved versions.
        data={'items':entries[:1],'next_before_version':entries[0]['version'] if len(entries)>1 else None}
    elif path.endswith('/runtime') or path=='/api/public/micro-apps/public-token':
        data={**runtime, 'version': (state['app'] or {}).get('latest_version') or runtime['version']}
    elif path.endswith('/data'):
        assert body['method']=='quote',body
        data={'method':'quote','data':{'quote':{'price':40.1}}}
    elif path.endswith('/share'):
        if method=='DELETE': state['share']=False;data={'ok':True}
        else: state['share']=True;data={'token':'public-token','share_path':'/micro-share/public-token','status':'active'}
    else:data={}
    route.fulfill(status=200,content_type='application/json',body=json.dumps(data,ensure_ascii=False))

def history_calls():
    return [row for row in state['calls'] if row['path'].endswith('/history')]

with sync_playwright() as p:
    browser=p.chromium.launch(headless=True)
    ctx=browser.new_context(viewport={'width':1440,'height':1000})
    ctx.route('**/api/**',handler)
    page=ctx.new_page(); errors=[]
    page.on('pageerror',lambda e:errors.append(str(e)))
    page.goto(BASE+'/1?demo=1',wait_until='networkidle')
    page.get_by_role('button',name='微投研',exact=True).click()
    expect(page.get_by_text('你的第一个研究面板，从一个想法开始')).to_be_visible()
    page.screenshot(path=str(OUT/'desktop-empty.png'))
    page.get_by_role('button',name='新建应用',exact=True).click()
    page.locator('#micro-prompt').fill(initial_prompt)
    page.get_by_role('button',name='交给 Bot 生成',exact=True).click()
    expect(page.get_by_role('heading',name='正在理解并整理需求',exact=True)).to_be_visible(timeout=10000)
    expect(page.get_by_role('button',name='保存到应用库',exact=True)).to_be_visible(timeout=10000)
    page.screenshot(path=str(OUT/'desktop-passed.png'))
    page.get_by_role('button',name='保存到应用库',exact=True).click()
    panel=page.frame_locator('iframe.micro-sandbox').frame_locator('iframe')
    expect(panel.locator('#value')).to_have_text('40.10',timeout=10000)
    assert page.locator('.micro-library-layer').count()==1
    assert page.locator('.micro-runtime-layer').count()==1
    assert page.locator('.micro-runtime-layer').get_by_role('button',name='再生成',exact=True).count()==0
    assert page.locator('iframe.micro-sandbox').get_attribute('sandbox')=='allow-scripts'
    assert panel.locator('body').evaluate("()=>{try{return parent.document.cookie}catch{return 'isolated'}}")=='isolated'
    page.screenshot(path=str(OUT/'desktop-runtime.png'))
    panel.locator('body').evaluate("() => dispatchEvent(new Event('error'))")
    page.locator('iframe.micro-sandbox').dispatch_event('load')
    expect(panel.locator('#value')).to_have_text('40.10')
    assert '面板运行出现问题' not in page.locator('.micro-runtime-layer').inner_text()
    assert page.locator('.micro-runtime-warning').count()==0
    panel.get_by_role('button',name='刷新行情').click()
    before=len(state['calls'])
    page.locator('.micro-runtime-layer').get_by_role('button',name='修改',exact=True).click()
    expect(page.get_by_role('heading',name='修改应用')).to_be_visible()
    assert page.locator('#micro-prompt').input_value()==''
    expect(page.get_by_text('Bot 会基于当前已保存的代码修改，保留与本次要求无关的内容。')).to_be_visible()
    expect(page.get_by_text('修改历史',exact=True)).to_be_visible()
    assert not history_calls()
    page.locator('#micro-prompt').fill(edit_prompt)
    page.get_by_role('button',name='交给 Bot 修改',exact=True).click()
    save=page.locator('.micro-editor-layer').get_by_role('button',name='保存到应用库',exact=True)
    expect(save).to_be_visible(timeout=10000)
    plan=page.locator('.micro-edit-plan')
    plan.get_by_text('查看检查结论和修改计划',exact=True).click()
    expect(plan.get_by_text('现有行情区域可以继续使用。')).to_be_visible()
    expect(plan.locator('ol li')).to_have_text(['定位指标说明','添加市净率说明'])
    generated=[row for row in state['calls'][before:] if row['method']=='POST' and row['path'].endswith('/generate')]
    assert len(generated)==1 and generated[0]['body']=={'instruction':edit_prompt}, generated
    assert generated[0]['path'].endswith('/'+app_id+'/generate')
    assert not any(row['path']=='/api/mybot/micro-apps' and row['method']=='POST' for row in state['calls'][before:])
    page.keyboard.press('Escape')
    library=page.locator('.micro-library-layer')
    pending_save=library.get_by_role('button',name='保存到应用库',exact=True)
    expect(pending_save).to_be_visible()
    expect(library.get_by_role('button',name='再生成',exact=True)).to_have_count(0)
    pending_save.click()
    expect(page.get_by_role('heading',name='修改应用')).to_be_visible()
    save.click()
    expect(page.locator('.micro-runtime-layer')).to_contain_text('版本 2')
    expect(panel.locator('#value')).to_have_text('40.10',timeout=10000)
    page.screenshot(path=str(OUT/'desktop-modified.png'))
    page.locator('.micro-runtime-layer').get_by_role('button',name='修改',exact=True).click()
    history=page.locator('.micro-history')
    expect(history).not_to_have_attribute('open','')
    assert not history_calls()
    history.get_by_text('修改历史',exact=True).click()
    expect(history.get_by_role('alert')).to_have_text('暂时无法加载修改历史。')
    history.get_by_role('button',name='重试',exact=True).click()
    latest=history.locator('.micro-history-entry').first
    expect(latest).to_contain_text('版本 2')
    expect(latest).to_contain_text(edit_summary)
    expect(latest.locator('time')).to_have_attribute('datetime',saved_at)
    expect(latest.locator('code')).to_have_text('index.html')
    latest.get_by_text('查看提示词',exact=True).click()
    prompt=latest.locator('.micro-history-instruction p')
    expect(prompt).to_be_visible()
    assert prompt.text_content()==edit_prompt
    expect(prompt).to_have_css('white-space','pre-wrap')
    history.get_by_role('button',name='加载更早的版本',exact=True).click()
    expect(history.locator('.micro-history-entry').last).to_contain_text('版本 1')
    expect(history.get_by_role('button',name='加载更早的版本',exact=True)).to_have_count(0)
    assert [row['query'].get('before_version') for row in history_calls()]==[None,None,['2']]
    page.screenshot(path=str(OUT/'desktop-edit-history.png'))
    page.keyboard.press('Escape')
    expect(page.locator('.micro-editor-layer')).to_have_count(0)
    expect(page.locator('.micro-library-layer')).to_be_visible()
    page.get_by_role('button',name='打开',exact=True).click()
    expect(panel.locator('#value')).to_have_text('40.10')
    page.get_by_role('button',name='分享',exact=True).click()
    page.get_by_role('button',name='生成分享链接',exact=True).click()
    expect(page.locator('#micro-share-link')).to_have_value(BASE+'/micro-share/public-token')
    page.screenshot(path=str(OUT/'desktop-share.png'))
    page.get_by_role('button',name='停用分享',exact=True).click()
    expect(page.get_by_text('分享链接已停用')).to_be_visible()
    page.locator('.micro-share-layer').get_by_role('button',name='关闭',exact=True).click()
    page.locator('.micro-runtime-layer').get_by_role('button',name='关闭',exact=True).click()
    page.set_viewport_size({'width':390,'height':844})
    expect(page.locator('.micro-library-layer .settings-modal')).to_be_visible()
    assert page.evaluate('document.documentElement.scrollWidth')<=390
    page.screenshot(path=str(OUT/'mobile-library.png'))
    page.get_by_role('button',name='打开',exact=True).click()
    expect(page.frame_locator('iframe.micro-sandbox').frame_locator('iframe').locator('#value')).to_have_text('40.10')
    page.screenshot(path=str(OUT/'mobile-runtime.png'))
    assert page.evaluate('document.documentElement.scrollWidth')<=390
    assert page.locator('.micro-runtime-layer .settings-modal').bounding_box()['width']<=390
    expect(page.locator('.micro-runtime-layer').get_by_role('button',name='再生成',exact=True)).to_have_count(0)
    page.locator('.micro-runtime-layer').get_by_role('button',name='关闭',exact=True).click()
    page.locator('.micro-library-layer').get_by_role('button',name='再生成',exact=True).click()
    assert page.locator('#micro-prompt').input_value()==initial_prompt
    expect(page.locator('.micro-history')).to_have_count(0)
    page.locator('#micro-prompt').fill('FAIL_FIXTURE: 测试自测失败和退款。')
    page.get_by_role('button',name='交给 Bot 生成',exact=True).click()
    expect(page.get_by_text('本次已扣点已退还。')).to_be_visible()
    assert page.get_by_role('button',name='保存到应用库',exact=True).count()==0
    assert 'self_test_failed' not in page.locator('.micro-editor-layer').inner_text()
    page.screenshot(path=str(OUT/'mobile-failed.png'))
    page.keyboard.press('Escape')
    library.get_by_role('button',name='打开',exact=True).click()
    page.locator('.micro-runtime-layer').get_by_role('button',name='修改',exact=True).click()
    page.locator('#micro-prompt').fill('NO_CHANGES_FIXTURE: 保持现有面板。')
    page.get_by_role('button',name='交给 Bot 修改',exact=True).click()
    expect(page.get_by_text('未产生代码改动，已保存版本仍可使用。')).to_be_visible()
    page.keyboard.press('Escape')
    library.get_by_role('button',name='打开',exact=True).click()
    expect(page.locator('.micro-runtime-layer')).to_contain_text('版本 2')
    expect(panel.locator('#value')).to_have_text('40.10')
    # Anonymous opening never uses the visitor's existing bearer token.
    before_public=len(history_calls())
    public=ctx.new_page()
    public.goto(BASE+'/micro-share/public-token',wait_until='networkidle')
    expect(public.frame_locator('iframe.micro-sandbox').frame_locator('iframe').locator('#value')).to_have_text('40.10')
    assert public.get_by_role('button',name='再生成',exact=True).count()==0
    assert public.get_by_role('button',name='修改',exact=True).count()==0
    assert public.locator('.micro-history').count()==0
    assert len(history_calls())==before_public
    assert all(not row['auth'] for row in state['calls'] if row['path'].startswith('/api/public/'))
    assert errors==[],errors
    print(json.dumps({'status':'passed','polls':state['polls'],'micro_http_calls':len(state['calls']),'page_errors':errors,'screenshots':[str(x) for x in OUT.glob('*.png')]},ensure_ascii=False))
    browser.close()
