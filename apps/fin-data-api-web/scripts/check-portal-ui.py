"""Deterministic portal browser acceptance. Every backend response is a test fixture.

Run against a local Vite dev/preview server. This does not verify live upstream
financial data or the deployed main-site authorization service.
"""
import json
import os
from pathlib import Path
from urllib.parse import urlsplit

from playwright.sync_api import expect, sync_playwright

BASE = os.environ.get('BASE_URL', 'http://127.0.0.1:5176').rstrip('/')
OUT = Path(os.environ.get('OUT_DIR', '/tmp/fin-data-api-portal-qa'))
OUT.mkdir(parents=True, exist_ok=True)
PREFIX = '/api/compat/v1'
QUERY = {'type': 'object', 'required': ['stockCode'], 'properties': {
    'stockCode': {'type': 'string', 'description': '股票代码', 'example': '000001'},
}}
RESPONSE = {'type': 'object', 'required': ['code', 'message', 'data'], 'properties': {
    'code': {'type': 'integer'}, 'message': {'type': 'string'},
    'data': {'type': 'array', 'items': {'type': 'object', 'properties': {'stockCode': {'type': 'string'}}}},
}}
OPERATIONS = [
    {'operationId': 'stock_basic', 'name': '股票基本信息', 'category': '沪深京', 'method': 'POST', 'path': f'{PREFIX}/stock/basic-info', 'status': 'available', 'coverage': '可映射', 'source': 'findata', 'description': '用于隔离验收的股票主档接口。', 'requestSchema': QUERY, 'responseSchema': RESPONSE, 'example': {'stockCode': '000001'}},
    {'operationId': 'fund_nav', 'name': '基金历史净值', 'category': '基金', 'method': 'POST', 'path': f'{PREFIX}/fund/nav/history', 'status': 'available', 'coverage': '可映射', 'source': 'ifund', 'description': '返回独立的单位与累计净值。', 'requestSchema': {'type': 'object', 'required': ['fundCode'], 'properties': {'fundCode': {'type': 'string', 'example': '110011'}}}, 'responseSchema': RESPONSE, 'example': {'fundCode': '110011'}},
    {'operationId': 'fund_attribution', 'name': '基金归因分析', 'category': '基金', 'method': 'POST', 'path': f'{PREFIX}/fund/performance-attribution', 'status': 'unavailable', 'coverage': '缺口', 'source': 'ifund', 'description': '待开放的隔离验收条目。', 'sourceWarnings': ['原文工具 ID 与其他条目重复，请按接口路径区分。']},
]
state = {'keys': [], 'calls': [], 'authenticated': True, 'success': 0}


def handle(route):
    request = route.request
    url = urlsplit(request.url)
    assert url.netloc == urlsplit(BASE).netloc, 'Unexpected network origin'
    path, method = url.path, request.method
    state['calls'].append((path, method))
    body = request.post_data_json if request.post_data else None
    status = 200
    payload = {}
    if path == '/catalog':
        payload = {'version': 'qa', 'operations': OPERATIONS}
    elif path == '/openapi.json':
        payload = {'openapi': '3.1.0', 'paths': {operation['path']: {operation['method'].lower(): {'responses': {'200': {'description': '成功'}, '401': {'description': 'API Key 无效'}}}} for operation in OPERATIONS[:2]}}
    elif path == '/console-api/session':
        if state['authenticated']:
            payload = {'user': {'id': 1, 'username': 'qa', 'display_name': '验收账号', 'email': 'qa@example.test'}, 'csrf_token': 'test-csrf'}
        else:
            status = 401
            payload = {'code': 40101, 'message': '请先登录'}
    elif path == '/console-api/login':
        state['authenticated'] = True
        route.fulfill(status=302, headers={'Location': '/console/keys'})
        return
    elif path == '/console-api/keys':
        if method == 'GET':
            payload = {'items': state['keys']}
        else:
            assert request.headers.get('x-csrf-token') == 'test-csrf'
            assert request.headers.get('cookie') == 'platform_session=test-cookie'
            metadata = {'id': str(len(state['keys']) + 1), 'name': body['name'], 'prefix': 'iv_test', 'status': 'active', 'created_at': '2026-11-05T01:00:00Z', 'last_used_at': None, 'expires_at': None, 'revoked_at': None}
            state['keys'].append(metadata)
            payload = {'key': metadata, 'api_key': 'iv_qa_plaintext_key'}
    elif path.endswith('/rotate'):
        assert request.headers.get('x-csrf-token') == 'test-csrf'
        assert body['grace_hours'] == 24
        state['keys'][0]['expires_at'] = '2026-11-06T01:00:00Z'
        metadata = {**state['keys'][0], 'id': '2', 'expires_at': None}
        state['keys'].append(metadata)
        payload = {'key': metadata, 'api_key': 'iv_qa_rotated_key'}
    elif path.startswith('/console-api/keys/') and method == 'DELETE':
        assert request.headers.get('x-csrf-token') == 'test-csrf'
        key = next(item for item in state['keys'] if item['id'] == path.rsplit('/', 1)[1])
        key.update(status='revoked', revoked_at='2026-11-05T03:00:00Z')
        payload = {'ok': True}
    elif path == '/console-api/usage':
        payload = {'daily_limit': 1000, 'used': state['success'], 'reserved': 0, 'remaining': 1000 - state['success'], 'reset_at': '2026-11-05T16:00:00Z', 'timezone': 'Asia/Shanghai', 'days': [{'date': f'2026-11-{day:02}', 'successful': state['success'] if day == 5 else 0, 'failed': 0, 'total': state['success'] if day == 5 else 0} for day in range(1, 6)], 'operations': [{'operationId': 'stock_basic', 'successful': state['success'], 'failed': 0, 'total': state['success']}]}
    elif path == '/console-api/logout':
        assert request.headers.get('x-csrf-token') == 'test-csrf'
        state['authenticated'] = False
        payload = {'ok': True}
    elif path.startswith(PREFIX):
        assert request.headers.get('apikey') == 'iv_qa_plaintext_key'
        assert not request.headers.get('cookie'), 'Data request must not send console cookies'
        assert body['stockCode'] == '000001'
        state['success'] += 1
        payload = {'code': 0, 'message': 'ok', 'data': [{'stockCode': '000001', 'stockName': 'MOCK 验收股票'}]}
    else:
        raise AssertionError(f'Unexpected fixture request {method} {path}')
    route.fulfill(status=status, json=payload)


with sync_playwright() as playwright:
    options = {'headless': True}
    if os.environ.get('PLAYWRIGHT_CHROMIUM_EXECUTABLE'):
        options['executable_path'] = os.environ['PLAYWRIGHT_CHROMIUM_EXECUTABLE']
    browser = playwright.chromium.launch(**options)
    context = browser.new_context(viewport={'width': 1440, 'height': 1000}, locale='zh-CN')
    context.add_cookies([{'name': 'platform_session', 'value': 'test-cookie', 'url': BASE}])
    context.route('**/catalog', handle)
    context.route('**/openapi.json', handle)
    context.route('**/console-api/**', handle)
    context.route('**/api/compat/v1/**', handle)
    page = context.new_page()
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    page.goto(BASE)
    expect(page.locator('.hero h1')).to_contain_text('连接你的应用。')
    page.screenshot(path=str(OUT / 'desktop-home.png'), full_page=True)
    page.get_by_role('link', name='浏览接口文档').click()
    page.get_by_role('textbox', name='搜索接口').fill('归因')
    expect(page.locator('.api-list a')).to_have_count(1)
    page.locator('.api-list a').click()
    expect(page.get_by_role('heading', name='基金归因分析')).to_be_visible()
    expect(page.get_by_role('note', name='参考定义说明')).to_contain_text('原文工具 ID 与其他条目重复')
    expect(page.get_by_role('link', name='在线试调', exact=True)).to_have_count(1)
    page.get_by_role('link', name='开发者控制台').click()
    page.get_by_role('textbox', name='新密钥名称').fill('验收应用')
    page.get_by_role('button', name='创建密钥', exact=True).click()
    expect(page.get_by_role('dialog')).to_be_visible()
    expect(page.get_by_role('dialog').get_by_text('iv_qa_plaintext_key', exact=True)).to_be_visible()
    page.get_by_role('button', name='用于本次试调').click()
    expect(page.get_by_label('API Key', exact=True)).to_have_value('iv_qa_plaintext_key')
    page.get_by_role('button', name='发送请求').click()
    expect(page.get_by_text('HTTP 200', exact=False)).to_be_visible()
    expect(page.locator('.try-result')).to_contain_text('MOCK 验收股票')
    assert page.evaluate('Object.keys(localStorage).length + Object.keys(sessionStorage).length') == 0
    page.screenshot(path=str(OUT / 'desktop-try.png'), full_page=True)
    page.get_by_role('link', name='开发者控制台').click()
    page.get_by_role('button', name='轮换', exact=True).click()
    page.get_by_role('button', name='创建新密钥', exact=True).click()
    expect(page.get_by_role('dialog')).to_contain_text('iv_qa_rotated_key')
    page.get_by_role('button', name='已保存，关闭').click()
    expect(page.locator('.keys-table tbody tr')).to_have_count(2)
    page.locator('.keys-table tbody tr').last.get_by_role('button', name='吊销').click()
    page.get_by_role('button', name='确认吊销').click()
    expect(page.locator('.keys-table tbody tr').last).to_contain_text('已吊销')
    page.get_by_role('link', name='用量与配额', exact=True).click()
    expect(page.get_by_role('heading', name='近七天调用')).to_be_visible()
    page.screenshot(path=str(OUT / 'desktop-usage.png'), full_page=True)
    page.set_viewport_size({'width': 390, 'height': 844})
    page.goto(BASE + '/docs')
    expect(page.get_by_role('heading', name='接口文档')).to_be_visible()
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), 'Mobile page overflows'
    page.screenshot(path=str(OUT / 'mobile-docs.png'), full_page=True)
    page.goto(BASE + '/console/keys')
    expect(page.get_by_role('heading', name='API Key', exact=True)).to_be_visible()
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), 'Mobile console overflows'
    page.screenshot(path=str(OUT / 'mobile-keys.png'), full_page=True)
    page.get_by_role('button', name='退出登录').click()
    page.goto(BASE + '/console/keys')
    expect(page.get_by_role('heading', name='进入开发者控制台')).to_be_visible()
    page.get_by_role('link', name='使用 Invstbot 账号登录').click()
    expect(page.get_by_role('heading', name='API Key', exact=True)).to_be_visible()
    assert not errors, errors
    print(json.dumps({'status': 'passed', 'fixture_requests': len(state['calls']), 'page_errors': errors, 'screenshots': str(OUT)}, ensure_ascii=False))
    browser.close()
