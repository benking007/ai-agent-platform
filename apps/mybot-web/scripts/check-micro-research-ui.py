"""Isolated browser acceptance for private candidates and explicit publication.

All API/data responses are MOCK fixtures; this does not verify live research.
Run against a local Vite dev/preview server with BASE_URL and optional OUT_DIR.
"""
import copy
import json
import os
from pathlib import Path
from urllib.parse import urlsplit
from playwright.sync_api import sync_playwright, expect

BASE = os.environ.get('BASE_URL', 'http://127.0.0.1:5191').rstrip('/')
OUT = Path(os.environ.get('OUT_DIR', '/tmp/mybot-micro-qa'))
OUT.mkdir(parents=True, exist_ok=True)
APP = 'a' * 32
state = {'app': None, 'runs': {}, 'versions': {}, 'history': [], 'calls': [], 'share': False, 'publish_error': False}


def requirements():
    return {'schema_version': 1, 'original_request': '比较银行行情并说明指标', 'goal': '银行行情互动研究 · MOCK',
            'functions': [{'id': 'f1', 'description': '刷新银行行情'}],
            'data_needs': [{'id': 'd1', 'kind': 'stock_quote', 'description': '公开银行股行情', 'status': 'supported'},
                           {'id': 'd2', 'kind': 'public_web', 'method': 'web_read', 'source': {'url': 'https://example.com/research'}, 'description': '公开研究网页', 'status': 'unverified'}],
            'acceptance': [{'id': 'a1', 'description': '点击刷新显示最新价格'}]}


def runtime(version=0, rid=None):
    return {'app_id': APP, 'version': version, 'run_id': rid, 'source': 'candidate' if rid else 'version',
            'published': bool(version and version == state['app']['published_version']), 'title': '银行研究 · MOCK QA',
            'manifest': {'permissions': ['quote']}, 'html': '''<!doctype html><html><head><style>body{margin:0;padding:24px;font-family:"Songti SC",Georgia,serif;color:#151719}h1{font-size:24px}button{background:#F31549;color:white;border:0;border-radius:24px;padding:12px 18px;font:inherit}#value{font-size:30px;padding:20px 0}</style></head><body><main><h1>银行研究 · MOCK QA</h1><p>测试夹具，不是真实行情。</p><p id="revision">REVISION</p><div id="value">加载中</div><button id="refresh">刷新行情</button></main><script>async function load(){try{let r=await invstbotMicro.quote({symbol:'600036',market:'CN'});document.getElementById('value').textContent=r.quote.price.toFixed(2)}catch{document.getElementById('value').textContent='数据不可用'}}document.getElementById('refresh').onclick=load;load()</script></body></html>'''.replace('REVISION', f'候选 {rid[-2:]}' if rid else f'保存版本 {version}')}


def handler(route):
    req = route.request
    url = urlsplit(req.url)
    path, method = url.path, req.method
    if url.netloc != urlsplit(BASE).netloc or not path.startswith(('/api/mybot/micro-apps', '/api/public/micro-apps/')):
        route.fulfill(status=404, json={'detail': 'Outside isolated micro fixture'})
        return
    body = req.post_data_json if req.post_data else {}
    state['calls'].append({'path': path, 'method': method, 'body': body, 'auth': req.headers.get('authorization')})
    data = {}
    if path == '/api/mybot/micro-apps':
        if method == 'GET': data = {'items': [state['app']] if state['app'] else []}
        else:
            state['app'] = {'id': APP, 'title': '银行研究 · MOCK QA', 'summary': '隔离验收夹具', 'prompt': body['prompt'], 'latest_version': 0, 'published_version': 0, 'latest_run': None}
            data = state['app']
    elif path.endswith('/generate'):
        assert 'prompt' in body or 'instruction' in body
        if 'base_run_id' in body: assert state['runs'][body['base_run_id']]['status'] == 'passed'
        rid = f'{len(state["runs"]) + 1:032x}'
        run = {'id': rid, 'status': 'queued', 'prompt': body.get('instruction', body.get('prompt')), 'polls': 0,
               'progress': [{'stage': 'prepare', 'mode': 'continue' if 'instruction' in body else 'create', 'requirements': requirements(), 'quality': {'vision_mode': 'advisory'}, 'compaction_count': 1, 'coding_resources': [{'id': 'visual-guide', 'version': 1, 'sha256': 'd' * 64}]}]}
        state['runs'][rid] = run
        state['app']['latest_run'] = run
        data = {'run': run}
    elif '/runs/' in path:
        rid = path.split('/runs/')[1].split('/')[0]
        run = state['runs'][rid]
        if path.endswith('/resume'):
            assert req.post_data is None
            run['resumed'] = True
            run['recovery'] = {'status': 'running', 'resumable': False, 'attempt': 2, 'checkpoint_revision': 1, 'checkpoint_at': '2026-11-05T06:00:00Z', 'remaining_seconds': 300}
            data = {'run': run}
        elif path.endswith('/stop'):
            run.update(status='stopped', error='generation_stopped', billing={'status': 'not_charged', 'points': 0})
            data = {'run': run}
        elif path.endswith('/discard'):
            run['status'] = 'discarded'
            data = {'run': run}
        elif path.endswith('/runtime'):
            assert run['status'] == 'passed'
            data = runtime(rid=rid)
        elif path.endswith('/data'):
            assert run['status'] == 'passed' and body['method'] == 'quote'
            data = {'data': {'quote': {'price': 40.1}}}
        else:
            run['polls'] += 1
            if run['status'] in ['queued', 'running']:
                waiting_resume = rid == f'{1:032x}' and not run.get('resumed')
                run['status'] = 'passed' if run['polls'] >= 2 and not waiting_resume else 'running'
                if waiting_resume:
                    run['recovery'] = {'status': 'resumable', 'resumable': True, 'attempt': 1, 'checkpoint_revision': 1, 'checkpoint_at': '2026-11-05T06:00:00Z', 'remaining_seconds': 300}
                run['progress'][0]['edit_plan'] = {'diagnosis': '现有行情交互可保留', 'steps': ['局部增加说明', '重新自测']}
                run['self_test'] = {'test': {'ok': True}, 'visual_qa': {'ok': True}, 'requirements': requirements(),
                    'business_acceptance': {'status': 'passed', 'scope': 'deterministic_browser', 'sources': [{'method': 'web_read', 'source': {'url': 'https://example.com/research'}, 'scope': 'read_only_source', 'result_fingerprint': 'a' * 64}], 'results': [
                        {'id': 'a1', 'description': '点击刷新显示最新价格', 'scenario': name, 'status': 'passed'}
                        for name in ['normal', 'empty', 'missing', 'upstream_error', 'slow']], 'unverified': []}}
                run['self_test']['visual_review'] = {'schema_version': 1, 'scope': 'multimodal_screenshot_review', 'status': 'passed', 'ok': True,
                    'summary': '桌面与窄屏文字清晰，主要操作可辨认。', 'issues': [{'severity': 'minor', 'viewport': 'narrow', 'category': 'layout', 'description': '工具栏留白可以更均衡。', 'suggestion': '略微增加操作按钮间距。'}],
                    'suggestions': ['保留清晰的指标说明。'], 'limitations': ['截图不验证线上行情。'], 'errors': [],
                    'evidence': [{'name': 'desktop', 'viewport': {'width': 960, 'height': 720}, 'sha256': 'e' * 64}, {'name': 'narrow', 'viewport': {'width': 360, 'height': 640}, 'sha256': 'f' * 64}]}
                if run['polls'] >= 2 and 'EARLY_STOP_FIXTURE' in (run.get('prompt') or ''):
                    run.update(status='failed', error='generation_no_progress', billing={'status': 'not_charged', 'points': 0})
                    run['self_test'] = {'continuation': {
                        'kind': 'failure_baseline', 'passed': False,
                        'files': {
                            'index.html': '<!doctype html><html><body><main><h1>早停草稿</h1></main></body></html>',
                            'manifest.json': '{"schema_version":1,"title":"早停草稿","entry":"index.html","layout":"adaptive","permissions":[]}',
                        },
                        'gaps': [{'id': 'title', 'reason': '标题还没改'}],
                    }}
                elif run['polls'] >= 2 and 'UNSUPPORTED_FIXTURE' in run['prompt']:
                    run.update(status='failed', error='generation_failed', billing={'status': 'not_charged', 'points': 0})
                    run['self_test']['requirements']['data_needs'] = [{'id': 'd2', 'kind': 'video_ocr', 'description': '视频 OCR', 'status': 'unsupported'}]
                    run['self_test']['business_acceptance'].update(status='failed', results=[], sources=[])
            data = {'run': run}
    elif '/versions/' in path:
        version = int(path.split('/versions/')[1].split('/')[0])
        assert version in state['versions']
        data = {'data': {'quote': {'price': 40.1}}} if path.endswith('/data') else runtime(version)
    elif path.endswith('/save'):
        run = state['runs'][body['run_id']]
        assert run['status'] == 'passed'
        version = state['app']['latest_version'] + 1
        state['versions'][version] = body['run_id']
        state['app']['latest_version'] = version
        run['status'] = 'saved'
        state['history'].insert(0, {'version': version, 'kind': 'continue' if version > 1 else 'create', 'instruction': run['prompt'],
            'saved_at': '2026-11-05T06:00:00Z', 'changed_files': ['index.html'], 'summary': '增加指标说明'})
        data = state['app']
    elif path.endswith('/publish') or path.endswith('/rollback'):
        if state['publish_error']:
            state['publish_error'] = False
            route.fulfill(status=503, json={'detail': 'MOCK 发布暂不可用，私有草稿已保存'})
            return
        assert body['version'] in state['versions']
        state['app']['published_version'] = body['version']
        data = state['app']
    elif path.endswith('/history'):
        data = {'items': [{**row, 'is_published': row['version'] == state['app']['published_version']} for row in state['history']], 'next_before_version': None}
    elif path.endswith('/share'):
        state['share'] = method != 'DELETE'
        data = {'token': 'public-token', 'share_path': '/micro-share/public-token'} if state['share'] else {'ok': True}
    elif path.startswith('/api/public/'):
        assert state['app']['published_version'] > 0
        assert not req.headers.get('authorization')
        data = {'data': {'quote': {'price': 40.1}}} if path.endswith('/data') else runtime(state['app']['published_version'])
    elif path.endswith('/runtime'): data = runtime(state['app']['latest_version'])
    elif path == f'/api/mybot/micro-apps/{APP}': data = state['app']
    if state['app'] is not None:
        state['app']['candidate_run'] = next((run for run in reversed(list(state['runs'].values())) if run['status'] == 'passed'), None)
    route.fulfill(status=200, content_type='application/json', body=json.dumps(data, ensure_ascii=False))


def button(layer, name): return layer.get_by_role('button', name=name, exact=True)
def panel(page): return page.frame_locator('iframe.micro-sandbox').frame_locator('iframe')
def show_tab(page, name):
    page.get_by_role('tab', name=name, exact=True).click()
def wait_candidate(page):
    expect(button(page, '保存私有草稿')).to_be_visible(timeout=12000)
    show_tab(page, '预览')
    expect(page.locator('.micro-candidate-preview')).to_be_visible(timeout=12000)
    expect(panel(page).locator('#value')).to_have_text('40.10', timeout=10000)
    show_tab(page, '研发')


with sync_playwright() as p:
    browser = p.chromium.launch(headless=True)
    ctx = browser.new_context(viewport={'width': 1440, 'height': 1000})
    ctx.route('**/api/**', handler)
    page = ctx.new_page()
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.goto(BASE + '/1?demo=1', wait_until='networkidle')
    button(page, '微投研').click()
    button(page, '新建应用').click()
    page.locator('#micro-prompt').fill('比较银行行情并说明指标')
    button(page, '交给 Bot 生成').click()
    expect(page.get_by_role('heading', name='本次任务可恢复')).to_be_visible(timeout=10000)
    button(page, '恢复同一任务').click()
    wait_candidate(page)
    resumes = [row for row in state['calls'] if row['path'].endswith('/resume')]
    assert len(resumes) == 1 and resumes[0]['path'].endswith('/' + f'{1:032x}' + '/resume')
    visual = page.locator('.micro-visual-evidence')
    visual.locator('summary').click()
    expect(visual.get_by_text('桌面与窄屏文字清晰，主要操作可辨认。')).to_be_visible()
    expect(visual.get_by_text('工具栏留白可以更均衡。')).to_be_visible()
    expect(visual.locator('code')).to_have_count(2)
    page.screenshot(path=str(OUT / 'desktop-visual-review.png'))
    visual.locator('summary').click()
    evidence = page.locator('.micro-evidence')
    evidence.nth(0).locator('summary').click()
    expect(page.get_by_text('公开研究网页', exact=True)).to_be_visible()
    expect(page.get_by_text('来源已读取', exact=True)).to_be_visible()
    evidence.nth(1).locator('summary').click()
    expect(page.get_by_text('空数据', exact=False)).to_be_visible()
    evidence.nth(0).locator('summary').click()
    evidence.nth(1).locator('summary').click()
    page.screenshot(path=str(OUT / 'desktop-private-candidate.png'))
    assert state['app']['latest_version'] == state['app']['published_version'] == 0
    first_run = state['app']['latest_run']['id']
    page.locator('#micro-prompt').fill('保留行情，增加市净率说明')
    button(page, '交给 Bot 修改').click()
    wait_candidate(page)
    generate_calls = [row for row in state['calls'] if row['path'].endswith('/generate')]
    assert generate_calls[-1]['body'] == {'instruction': '保留行情，增加市净率说明', 'base_run_id': first_run}
    assert len([row for row in state['calls'] if row['method'] == 'POST' and row['path'] == '/api/mybot/micro-apps']) == 1
    page.locator('#micro-prompt').fill('停止这次编辑并保留已有候选')
    button(page, '交给 Bot 修改').click()
    button(page, '停止生成').click()
    expect(page.get_by_role('heading', name='本次生成已停止')).to_be_visible()
    button(page, '回到已通过候选').click()
    button(page, '丢弃候选').click()
    button(page, '确认丢弃').click()
    expect(page.locator('.micro-editor-layer')).to_have_count(0)
    # The older paid candidate still has a recovery entry after a later stop.
    button(page, '候选预览').click()
    show_tab(page, '预览')
    expect(panel(page).locator('#revision')).to_have_text('候选 01')
    show_tab(page, '研发')
    button(page, '丢弃候选').click()
    button(page, '确认丢弃').click()
    button(page, '继续编辑').click()
    page.locator('#micro-prompt').fill('准备可停止任务')
    button(page, '交给 Bot 生成').click()
    button(page, '停止生成').click()
    expect(page.get_by_role('heading', name='本次生成已停止')).to_be_visible()
    page.locator('#micro-prompt').fill('制作银行行情面板')
    button(page, '交给 Bot 生成').click()
    wait_candidate(page)
    button(page, '保存私有草稿').click()
    expect(page.locator('.micro-runtime-layer')).to_contain_text('私有草稿')
    assert state['app']['latest_version'] == 1 and state['app']['published_version'] == 0
    expect(button(page.locator('.micro-runtime-layer'), '分享')).to_have_count(0)
    button(page, '发布此版本').click()
    expect(page.get_by_text('版本已发布，公开分享已更新。')).to_be_visible()
    button(page, '分享').click()
    button(page, '生成分享链接').click()
    expect(page.locator('#micro-share-link')).to_have_value(BASE + '/micro-share/public-token')
    button(page.locator('.micro-share-layer'), '关闭').click()
    public = ctx.new_page()
    public.goto(BASE + '/micro-share/public-token', wait_until='networkidle')
    expect(public.locator('.micro-runtime-meta')).to_contain_text('版本 1')
    button(page.locator('.micro-runtime-layer'), '修改').click()
    page.locator('#micro-prompt').fill('添加第二版说明')
    button(page, '交给 Bot 修改').click()
    wait_candidate(page)
    # Save-and-publish failure leaves a durable private version and a publish retry.
    state['publish_error'] = True
    button(page, '保存并发布').click()
    expect(page.get_by_text('私有草稿已保存；发布状态暂未确认，可刷新检查或重试发布。')).to_be_visible()
    expect(page.locator('.micro-runtime-layer .error-notice')).to_be_visible()
    assert state['app']['latest_version'] == 2 and state['app']['published_version'] == 1
    public.reload(wait_until='networkidle')
    expect(public.locator('.micro-runtime-meta')).to_contain_text('版本 1')
    button(page, '发布此版本').click()
    assert state['app']['published_version'] == 2
    public.reload(wait_until='networkidle')
    expect(public.locator('.micro-runtime-meta')).to_contain_text('版本 2')
    history = page.locator('.micro-owner-history .micro-history')
    history.locator('summary').first.click()
    older = history.locator('.micro-history-entry').filter(has_text='版本 1')
    button(older, '预览此版本').click()
    expect(panel(page).locator('#revision')).to_have_text('保存版本 1')
    button(older, '恢复并发布').click()
    button(history, '确认恢复并发布').click()
    expect(page.get_by_text('历史版本已恢复发布。')).to_be_visible()
    assert state['app']['latest_version'] == 2 and state['app']['published_version'] == 1
    public.reload(wait_until='networkidle')
    expect(public.locator('.micro-runtime-meta')).to_contain_text('版本 1')
    page.screenshot(path=str(OUT / 'desktop-restored-publication.png'))
    assert public.locator('.micro-owner-history').count() == 0
    assert button(public, '修改').count() == button(public, '分享').count() == 0
    # Candidate review and explicit decisions remain usable at a narrow viewport.
    button(page, '返回最新草稿').click()
    button(page.locator('.micro-runtime-layer'), '修改').click()
    page.locator('#micro-prompt').fill('调整指标说明')
    button(page, '交给 Bot 修改').click()
    wait_candidate(page)
    page.set_viewport_size({'width': 390, 'height': 844})
    show_tab(page, '预览')
    expect(panel(page).locator('#value')).to_have_text('40.10')
    assert page.evaluate('document.documentElement.scrollWidth') <= 390
    assert page.locator('.micro-editor-layer .settings-modal').bounding_box()['width'] <= 390
    show_tab(page, '研发')
    button(page, '保存私有草稿').scroll_into_view_if_needed()
    page.screenshot(path=str(OUT / 'mobile-candidate-decisions.png'))
    english_ctx = browser.new_context(viewport={'width': 1280, 'height': 900})
    english_ctx.add_init_script("localStorage.setItem('mybot_lang','en')")
    english_ctx.route('**/api/**', handler)
    english = english_ctx.new_page()
    english.goto(BASE + '/1?demo=1', wait_until='networkidle')
    english.locator('.micro-research-entry').click()
    button(english, 'Candidate preview').click()
    expect(button(english, 'Save private draft')).to_be_visible()
    expect(button(english, 'Save and publish')).to_be_visible()
    english.locator('.micro-evidence').first.locator('summary').click()
    expect(english.get_by_text('Source read completed', exact=True)).to_be_visible()
    english.locator('.micro-evidence').first.locator('summary').click()
    english.screenshot(path=str(OUT / 'english-private-candidate.png'))
    page.locator('#micro-prompt').fill('UNSUPPORTED_FIXTURE: 需要视频 OCR')
    button(page, '交给 Bot 修改').click()
    expect(page.get_by_role('heading', name='这次面板还没有准备好')).to_be_visible(timeout=12000)
    page.locator('.micro-evidence').first.locator('summary').click()
    expect(page.get_by_text('视频 OCR', exact=True)).to_be_visible()
    expect(page.get_by_text('未支持', exact=True)).to_be_visible()
    expect(button(page, '保存私有草稿')).to_have_count(0)
    page.screenshot(path=str(OUT / 'mobile-unsupported-failed.png'))
    snapshot = copy.deepcopy({
        'app': state['app'], 'runs': state['runs'], 'versions': state['versions'],
        'history': state['history'], 'share': state['share'], 'publish_error': state['publish_error'],
    })
    state.update(app=None, runs={}, versions={}, history=[], share=False, publish_error=False)
    finish = browser.new_context(viewport={'width': 1440, 'height': 1000})
    finish.route('**/api/**', handler)
    finish_page = finish.new_page()
    finish_errors = []
    finish_page.on('pageerror', lambda error: finish_errors.append(str(error)))
    finish_page.goto(BASE + '/1?demo=1', wait_until='networkidle')

    def generates():
        return [row for row in state['calls'] if row['method'] == 'POST' and row['path'].endswith('/generate')]

    def wait_generate(previous):
        for _ in range(40):
            rows = generates()
            if len(rows) > previous:
                return rows[previous]
            finish_page.wait_for_timeout(300)
        raise AssertionError('generation request was not sent')

    button(finish_page, '微投研').click()
    button(finish_page, '新建应用').click()
    finish_page.locator('#micro-prompt').fill('EARLY_STOP_FIXTURE 比较银行行情')
    button(finish_page, '交给 Bot 生成').click()
    expect(finish_page.locator('.micro-early-stop')).to_be_visible(timeout=12000)
    expect(finish_page.locator('.micro-early-stop-reason')).to_contain_text('已停止')
    expect(finish_page.get_by_role('button', name='重新生成', exact=True)).to_have_count(1)
    expect(finish_page.locator('#micro-panel-research')).to_be_visible()
    show_tab(finish_page, '预览')
    expect(finish_page.locator('#micro-panel-research')).to_be_hidden()
    expect(finish_page.locator('#micro-panel-preview')).to_be_visible()
    expect(finish_page.locator('.micro-early-stop')).to_be_visible()
    expect(finish_page.locator('.micro-early-stop-reason')).to_be_visible()
    show_tab(finish_page, '研发')
    expect(finish_page.locator('.micro-early-stop')).to_be_visible()
    seen = len(generates())
    button(finish_page.locator('.micro-early-stop'), '继续').click()
    continued = wait_generate(seen)
    assert continued['body'] == {'prompt': 'EARLY_STOP_FIXTURE 比较银行行情'}
    assert 'restart' not in continued['body']
    expect(button(finish_page, '重新生成')).to_be_visible(timeout=12000)
    seen = len(generates())
    button(finish_page, '重新生成').click()
    restarted = wait_generate(seen)
    assert restarted['body']['restart'] is True
    assert restarted['body']['prompt'] == 'EARLY_STOP_FIXTURE 比较银行行情'
    assert 'instruction' not in restarted['body']
    expect(button(finish_page, '重新生成')).to_be_visible(timeout=12000)
    expect(finish_page.get_by_role('button', name='重新生成', exact=True)).to_have_count(1)
    button(finish_page.locator('.micro-early-stop'), '关闭').click()
    expect(finish_page.locator('.micro-editor-layer')).to_have_count(0)
    button(finish_page, '继续编辑').click()
    expect(finish_page.locator('.micro-early-stop')).to_be_visible()
    finish_page.locator('#micro-prompt').fill('准备停止的任务')
    button(finish_page, '继续修改这份草稿').click()
    expect(button(finish_page, '停止生成')).to_be_visible(timeout=10000)
    button(finish_page, '停止生成').click()
    expect(finish_page.locator('.micro-early-stop-reason')).to_contain_text('本次生成已停止')
    show_tab(finish_page, '预览')
    expect(finish_page.locator('.micro-early-stop')).to_be_visible()
    expect(finish_page.locator('#micro-panel-research')).to_be_hidden()
    expect(finish_page.locator('.micro-preview-placeholder')).to_contain_text('这次没有可改的页面。')
    finish_page.screenshot(path=str(OUT / 'early-stop-preview.png'))
    show_tab(finish_page, '研发')
    seen = len(generates())
    button(finish_page.locator('.micro-early-stop'), '继续').click()
    stopped_continue = wait_generate(seen)
    assert stopped_continue['body'] == {'prompt': '准备停止的任务'}
    assert 'restart' not in stopped_continue['body']
    assert finish_errors == [], finish_errors
    finish.close()
    state.update(snapshot)
    assert errors == [], errors
    assert all(not row['auth'] for row in state['calls'] if row['path'].startswith('/api/public/'))
    print(json.dumps({'status': 'passed', 'fixture': True, 'micro_http_calls': len(state['calls']), 'saved_version': state['app']['latest_version'], 'published_version': state['app']['published_version'], 'page_errors': errors, 'screenshots': [str(path) for path in OUT.glob('*.png')]}, ensure_ascii=False))
    browser.close()
