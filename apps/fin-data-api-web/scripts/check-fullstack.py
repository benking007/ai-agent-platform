"""Real portal + compat service browser acceptance with controlled source responses.

The gateway, database, Key lifecycle, quotas, schemas, static site and browser
are real. Only the external identity issuer and financial source responses are
fixtures. No production account, source or API Key is used.
"""
import json
import os
from collections import Counter
from pathlib import Path
import socket
import sys
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
from fastapi.responses import RedirectResponse
from playwright.sync_api import expect, sync_playwright
import uvicorn

REPO = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO / 'services/fin_data_compat'))
from compat.config import Settings
from compat.main import create_app

OUT = Path(os.environ.get('OUT_DIR', '/tmp/fin-data-api-fullstack-qa'))
OUT.mkdir(parents=True, exist_ok=True)
state = {'source_calls': [], 'issuer_calls': 0}


def upstream(request):
    path = request.url.path
    if path == '/api/auth/data-platform/exchange':
        body = json.loads(request.content)
        assert body['code'] == 'isolated-issuer-code'
        assert body['code_verifier']
        state['issuer_calls'] += 1
        return httpx.Response(200, json={'issuer': origin, 'sub': 'qa-1', 'username': 'qa', 'display_name': '全链路验收账号', 'email': 'qa@example.test'})
    if path == '/api/auth/token/exchange':
        assert request.headers['Authorization'] == 'Bearer private-fixture-pat'
        return httpx.Response(200, json={'access_token': 'private-fixture-jwt'})
    state['source_calls'].append(path)
    assert path.startswith('/api/open-data/v1/')
    if path.endswith('/stock/basic-info'):
        assert request.headers['X-Fin-Data-Token'] == 'private-fixture-token'
        row = {'code': '000001', 'ts_code': '000001.SZ', 'name': 'MOCK 股票主档', 'exchange': 'SZSE', 'list_date': '19910403'}
        source = 'core_instruments'
    elif path.endswith('/fund/nav'):
        assert request.headers['Authorization'] == 'Bearer private-fixture-jwt'
        row = {'fund_code': '110011', 'trade_date': '2026-11-04', 'nav': 1.2, 'acc_nav': 3.5, 'adj_nav': 4.7, 'adj_src': 'tushare'}
        source = 'ifund'
    elif path.endswith('/calendar'):
        row = {'market': 'SH', 'trade_date': request.url.params['start_date'], 'is_trade_day': 1}
        source = 'core_trade_calendar'
    else:
        raise AssertionError('Unexpected source fixture endpoint')
    return httpx.Response(200, json={'items': [row], 'total': 1, 'page': int(request.url.params.get('page', 1)), 'page_size': int(request.url.params.get('page_size', 100)), 'source': source})


with tempfile.TemporaryDirectory(prefix='fin-api-fullstack-') as directory:
    with socket.socket() as probe:
        probe.bind(('127.0.0.1', 0))
        port = probe.getsockname()[1]
    origin = f'http://127.0.0.1:{port}'
    settings = Settings(database=str(Path(directory) / 'platform.sqlite3'), public_origin=origin,
                        sso_origin=origin, sso_api_origin='https://issuer-fixture.example',
                        client_secret='isolated-fixture-client-secret-value',
                        findata_url='https://findata-fixture.example', findata_token='private-fixture-token',
                        ifund_url='https://ifund-fixture.example', ifund_pat='private-fixture-pat',
                        web_dist=str(REPO / 'apps/fin-data-api-web/dist'))
    app = create_app(settings, http_client=httpx.AsyncClient(transport=httpx.MockTransport(upstream)))

    @app.middleware('http')
    async def fixture_issuer(request, call_next):
        if request.url.path == '/data-platform/authorize':
            query = request.query_params
            assert query['code_challenge_method'] == 'S256'
            assert query['redirect_uri'] == settings.redirect_uri
            callback = settings.redirect_uri + '?' + urlencode({'code': 'isolated-issuer-code', 'state': query['state']})
            return RedirectResponse(callback, status_code=302)
        return await call_next(request)
    server = uvicorn.Server(uvicorn.Config(app, host='127.0.0.1', port=port, log_level='error'))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    try:
        for _ in range(100):
            if server.started:
                break
            time.sleep(.05)
        assert server.started, 'Local QA server did not start'
        catalog = httpx.get(origin + '/catalog').json()
        operations = catalog['operations']
        stock = next(operation for operation in operations if operation['path'] == '/api/compat/v1/stock/basic-info')
        nav = next(operation for operation in operations if operation['path'] == '/api/compat/v1/fund/nav/history')
        calendar = next(operation for operation in operations if operation['path'] == '/api/compat/v1/trade-calender/cn/is-trade-date')
        with sync_playwright() as playwright:
            options = {'headless': True}
            if os.environ.get('PLAYWRIGHT_CHROMIUM_EXECUTABLE'):
                options['executable_path'] = os.environ['PLAYWRIGHT_CHROMIUM_EXECUTABLE']
            browser = playwright.chromium.launch(**options)
            context = browser.new_context(viewport={'width': 1440, 'height': 1000}, locale='zh-CN')

            page = context.new_page()
            errors = []
            page.on('pageerror', lambda error: errors.append(str(error)))
            page.goto(origin + '/console/keys')
            expect(page.get_by_role('heading', name='进入开发者控制台')).to_be_visible()
            page.get_by_role('link', name='使用 Invstbot 账号登录').click()
            expect(page.get_by_role('heading', name='API Key', exact=True)).to_be_visible()
            page.get_by_role('textbox', name='新密钥名称').fill('全链路验收')
            page.get_by_role('button', name='创建密钥', exact=True).click()
            expect(page.get_by_role('dialog')).to_be_visible()
            secret = page.locator('.secret-value > code').inner_text()
            page.get_by_role('button', name='用于本次试调').click()
            page.get_by_label('选择接口').select_option(stock['id'])
            page.get_by_role('button', name='发送请求').click()
            expect(page.locator('.try-result')).to_contain_text('HTTP 200')
            expect(page.locator('.try-result')).to_contain_text('MOCK 股票主档')
            page.get_by_label('选择接口').select_option(calendar['id'])
            page.get_by_role('button', name='发送请求').click()
            expect(page.locator('.try-result')).to_contain_text('HTTP 200')
            expect(page.locator('.try-result')).to_contain_text('"data": true')
            page.get_by_label('选择接口').select_option(nav['id'])
            page.get_by_role('button', name='发送请求').click()
            expect(page.locator('.try-result')).to_contain_text('HTTP 200')
            expect(page.locator('.try-result')).to_contain_text('"nav": 1.2')
            expect(page.locator('.try-result')).to_contain_text('"navAcc": 3.5')
            assert page.evaluate('Object.keys(localStorage).length + Object.keys(sessionStorage).length') == 0
            page.screenshot(path=str(OUT / 'real-gateway-nav.png'), full_page=True)
            page.get_by_role('link', name='开发者控制台').click()
            page.get_by_role('button', name='轮换', exact=True).click()
            page.get_by_label('旧密钥宽限期').select_option('0')
            page.get_by_role('button', name='创建新密钥', exact=True).click()
            expect(page.get_by_role('dialog')).to_be_visible()
            rotated = page.locator('.secret-value > code').inner_text()
            page.get_by_role('button', name='已保存，关闭').click()
            response = httpx.post(origin + '/api/compat/v1/stock/basic-info', headers={'apiKey': secret}, json={'stockCode': '000001'})
            assert response.status_code == 401 and response.json()['code'] == 40101
            # The rotated active key is the only row with an enabled revoke button.
            buttons = page.get_by_role('button', name='吊销', exact=True)
            for index in range(buttons.count()):
                if buttons.nth(index).is_enabled():
                    buttons.nth(index).click()
                    break
            page.get_by_role('button', name='确认吊销').click()
            expect(page.get_by_role('dialog')).to_have_count(0)
            response = httpx.post(origin + '/api/compat/v1/stock/basic-info', headers={'apiKey': rotated}, json={'stockCode': '000001'})
            assert response.status_code == 401 and response.json()['code'] == 40101
            page.get_by_role('link', name='用量与配额', exact=True).click()
            expect(page.locator('.usage-metrics')).to_contain_text('已用额度')
            expect(page.locator('.usage-metrics .card').nth(1)).to_contain_text('3')
            page.screenshot(path=str(OUT / 'real-gateway-usage.png'), full_page=True)
            page.set_viewport_size({'width': 390, 'height': 844})
            page.goto(origin + '/docs')
            expect(page.get_by_role('heading', name='接口文档')).to_be_visible()
            roots = list(dict.fromkeys(operation['categoryPath'][0] for operation in operations))
            assert page.locator('.docs-sidebar nav button').count() == len(roots) + 1
            actual_roots = page.locator('.docs-sidebar nav button').evaluate_all('(items) => items.slice(1).map((item) => item.title)')
            assert actual_roots == roots
            page.locator('.docs-sidebar button[title="沪深京数据"]').click()
            expect(page.locator('.docs-sidebar button[title="沪深京数据 / 股票行情 / 未复权行情"]')).to_be_visible()
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
            page.screenshot(path=str(OUT / 'real-catalog-mobile.png'), full_page=True)
            duplicates = Counter(operation['operationId'] for operation in operations)
            for operation in operations:
                if duplicates[operation['operationId']] > 1:
                    target = '/docs/' + operation['categoryPath'][0] + '/' + operation['id']
                    page.goto(origin + target)
                    expect(page.locator('.api-detail h1')).to_have_text(operation['name'])
                    expect(page.locator('.api-detail > .endpoint')).to_have_text(operation['path'])
            assert not errors, errors
            assert state['issuer_calls'] == 1
            print(json.dumps({'status': 'passed', 'catalog_operations': len(operations), 'source_calls': state['source_calls'], 'issuer_exchanges': state['issuer_calls'], 'screenshots': str(OUT), 'page_errors': errors}, ensure_ascii=False))
            browser.close()
    finally:
        server.should_exit = True
        thread.join(5)
