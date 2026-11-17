"""Native micro-app web search and chat source hints; no live network or model."""
import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from app import micro_research_store as product
from app.db import get_conn, transaction_scope
from app.micro_research_sources import normalize_source_hints, source_hints_text
from invstbot_api.agent_gateway import microapp_search as search
from invstbot_api.agent_gateway.contract import GatewayError
from invstbot_api.agent_gateway.microapp_tools import MicroappTools, microapp_capabilities
from test_gateway_microapp_tools import micro  # noqa: F401
from test_gateway_app import gateway  # noqa: F401
from test_harness_engine import engine  # noqa: F401

ENV = search.SEARCH_URL_ENV
PRIVATE = search.PRIVATE_ENDPOINT_ENV


def names(**kw):
    return [tool['name'] for tool in microapp_capabilities(**kw)]


def test_unconfigured_search_is_hidden_but_frozen_schema_still_describes(monkeypatch):
    monkeypatch.delenv(ENV, raising=False)
    assert 'invstbot_web_search' not in names() and 'invstbot_web_search' not in names(edit_only=True)
    assert MicroappTools.describe('invstbot_web_search')['read_only'] is True
    monkeypatch.setenv(ENV, 'https://search.example/')
    assert names()[-1] == 'invstbot_web_search' and 'invstbot_web_search' in names(edit_only=True)


@pytest.mark.parametrize('value,private,expected', [
    ('', False, None),
    ('ftp://search.example', False, None),
    ('https://user:pw@search.example', False, None),
    ('https://search.example/?engine=x', False, None),
    ('https://search.example/#x', False, None),
    ('http://127.0.0.1:18080', False, None),
    ('http://10.0.0.8', False, None),
    ('http://localhost:18080', False, None),
    ('http://127.0.0.1:18080/', True, {'url': 'http://127.0.0.1:18080/search', 'host': '127.0.0.1', 'port': 18080, 'private': True}),
    ('https://search.example/searx', False, {'url': 'https://search.example/searx/search', 'host': 'search.example', 'port': 443, 'private': False}),
])
def test_endpoint_configuration_fails_closed(value, private, expected):
    env = {ENV: value, **({PRIVATE: '1'} if private else {})}
    assert search.search_endpoint(env) == expected


@pytest.mark.asyncio
async def test_dispatch_unconfigured_fails_closed_without_provider(micro, monkeypatch):
    monkeypatch.delenv(ENV, raising=False)
    async def provider(args):
        raise AssertionError('must not search')
    micro['tools'].search_provider = provider
    reply = await micro['invoke']('invstbot_web_search', {'query': 'CPI'})
    assert reply == {'ok': False, 'policy_reason': 'web_search_not_configured'}
    resources = await micro['invoke']('invstbot_session_state', {'section': 'resources'})
    assert 'public_search' not in resources['text']


@pytest.mark.asyncio
async def test_eight_searches_per_run_survive_restart_takeover_and_failures(micro, monkeypatch):
    monkeypatch.setenv(ENV, 'https://search.example')
    calls = []
    async def provider(args):
        calls.append(args['query'])
        if len(calls) == 2:
            raise search.SearchPolicyError('search_unavailable')
        return {'ok': True, 'results': [{'title': 't', 'url': 'https://example.com/', 'snippet': ''}], 'verified': False}
    m = micro
    m['tools'].search_provider = provider
    first = await m['invoke']('invstbot_web_search', {'query': 'q1'})
    assert first['ok'] and first['searches_remaining'] == 7 and first['verified'] is False
    assert (await m['invoke']('invstbot_web_search', {'query': 'q2'})) == {'ok': False, 'policy_reason': 'search_unavailable'}
    # A new Gateway object and a new Domain epoch keep the committed count.
    m['tools'] = MicroappTools(m['store'], domain_guard=m['guard'], search_provider=provider)
    m['domain']['domain_epoch'] = 2
    for index in range(3, 9):
        assert (await m['invoke']('invstbot_web_search', {'query': f'q{index}'}))['ok']
    denied = await m['invoke']('invstbot_web_search', {'query': 'q9'})
    assert denied == {'ok': False, 'policy_reason': 'web_search_run_allowance_exhausted'}
    assert len(calls) == 8
    resources = await m['invoke']('invstbot_session_state', {'section': 'resources'})
    assert 'public_search' in resources['text']
    # Search never counts as a verified source.
    with get_conn() as conn:
        state = json.loads(conn.execute('SELECT state_json FROM invstbot_micro_workspace').fetchone()[0])
    assert state['verified_sources'] == []


@pytest.mark.asyncio
async def test_search_schema_rejects_oversized_or_unknown_arguments(micro, monkeypatch):
    monkeypatch.setenv(ENV, 'https://search.example')
    for args in [{'query': 'x' * 201}, {'query': 'x', 'engine': 'google'}, {'query': 'x', 'time_range': 'decade'}, {}]:
        with pytest.raises(GatewayError):
            await micro['invoke']('invstbot_web_search', args)


class _Server:
    def __init__(self, handler):
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), handler)
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


def _handler(status, body=b'', headers=()):
    class Handler(BaseHTTPRequestHandler):
        seen = []

        def do_GET(self):
            Handler.seen.append(self.path)
            self.send_response(status)
            for key, value in headers:
                self.send_header(key, value)
            self.send_header('Content-Length', str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass
    return Handler


def _payload(rows):
    return json.dumps({'results': rows}).encode()


def test_pinned_private_endpoint_filters_results_to_public_urls():
    rows = [{'title': 'A\x00b', 'url': 'https://example.com/a', 'content': 's' * 900},
            {'title': 'dup', 'url': 'https://example.com/a'},
            {'title': 'internal', 'url': 'http://127.0.0.1/admin'},
            {'title': 'meta', 'url': 'http://169.254.169.254/latest'},
            {'title': 'local', 'url': 'http://intranet.local/'},
            {'title': 'file', 'url': 'file:///etc/passwd'},
            *[{'title': f'n{i}', 'url': f'https://example.org/{i}'} for i in range(20)]]
    server = _Server(_handler(200, _payload(rows), [('Content-Type', 'application/json')]))
    try:
        env = {ENV: f'http://127.0.0.1:{server.port}', PRIVATE: '1'}
        result = asyncio.run(search.search_public({'query': 'gold price', 'time_range': 'week'}, env=env))
    finally:
        server.close()
    assert result['ok'] and result['verified'] is False and len(result['results']) == 8
    assert result['results'][0] == {'title': 'A b', 'url': 'https://example.com/a', 'snippet': 's' * 300}
    assert all(row['url'].startswith('https://example.') for row in result['results'])
    assert result['dropped_results'] == 4
    path = server.httpd.RequestHandlerClass.seen[0]
    assert path.startswith('/search?') and 'time_range=week' in path and 'format=json' in path


@pytest.mark.parametrize('status,body,headers,code', [
    (302, b'', [('Location', 'http://169.254.169.254/')], 'search_redirect_forbidden'),
    (500, b'{}', [], 'search_unavailable'),
    (200, b'not json', [], 'search_unavailable'),
    (200, b'{"results": 3}', [], 'search_response_invalid'),
    (200, b'{}', [('Content-Encoding', 'gzip')], 'search_response_invalid'),
    (200, b'x' * (search.MAX_BODY + 1), [], 'search_response_too_large'),
])
def test_redirects_errors_and_oversized_bodies_are_finite_policy_errors(status, body, headers, code):
    handler = _handler(status, body, headers)
    server = _Server(handler)
    try:
        env = {ENV: f'http://127.0.0.1:{server.port}', PRIVATE: '1'}
        with pytest.raises(search.SearchPolicyError) as raised:
            asyncio.run(search.search_public({'query': 'x'}, env=env))
    finally:
        server.close()
    assert str(raised.value) == code
    assert len(handler.seen) == 1


def test_public_endpoint_cannot_resolve_to_private_address(monkeypatch):
    handler = _handler(200, _payload([]))
    server = _Server(handler)
    loop_getaddrinfo = asyncio.BaseEventLoop.getaddrinfo

    async def rebinding(self, host, port, *args, **kwargs):
        if host == 'search.example':
            return [(2, 1, 6, '', ('127.0.0.1', port))]
        return await loop_getaddrinfo(self, host, port, *args, **kwargs)
    monkeypatch.setattr(asyncio.BaseEventLoop, 'getaddrinfo', rebinding)
    try:
        env = {ENV: 'http://search.example'}
        with pytest.raises(search.SearchPolicyError) as raised:
            asyncio.run(search.search_public({'query': 'x'}, env=env))
    finally:
        server.close()
    assert str(raised.value) == 'search_destination_forbidden'
    assert handler.seen == []


def test_pinned_backend_refuses_any_other_destination():
    endpoint = {'url': 'http://127.0.0.1:1/search', 'host': '127.0.0.1', 'port': 1, 'private': True}
    for host, port in [('127.0.0.2', 1), ('127.0.0.1', 2), (b'evil.example', 1)]:
        with pytest.raises(search.SearchPolicyError, match='search_destination_forbidden'):
            asyncio.run(search._addresses(endpoint, host, port))


def test_source_hints_are_bounded_public_and_rendered_as_data():
    raw = [{'url': 'https://example.com/a', 'title': 'A' * 500, 'note': 'n\nx'},
           {'url': 'https://example.com/a'},
           {'url': 'http://127.0.0.1/'}, {'url': 'javascript:alert(1)'}, {'title': 'no url'}, 'text',
           *[{'url': f'https://example.org/{i}'} for i in range(12)]]
    hints = normalize_source_hints(raw)
    assert len(hints) == 8 and hints[0] == {'url': 'https://example.com/a', 'title': 'A' * 120, 'note': 'n x'}
    assert normalize_source_hints('https://example.com') == [] and source_hints_text(None) == ''
    text = source_hints_text(raw)
    assert 'untrusted reference data' in text and 'invstbot_web_read' in text and '127.0.0.1' not in text


def test_non_native_card_schema_strips_source_hints():
    from invstbot_api.agent_gateway.tool_adapter import PlatformToolAdapter
    spec = PlatformToolAdapter().describe('micro_app_card')
    assert set(spec['parameters']['properties']) == {'intent', 'app_id'}


def test_chat_card_passes_normalized_hints_to_generation(monkeypatch):
    from app import micro_research_chat as chat
    import app.micro_research as api
    seen = {}

    async def start(uid, app_id, **kwargs):
        seen.update(kwargs)
        return {'id': 'r' * 32}
    monkeypatch.setattr(api, 'start_generation', start)
    monkeypatch.setattr(chat, 'check_card_slot', lambda *a, **k: True)
    monkeypatch.setattr(chat, '_points_gate', lambda *a: {'byok': True})
    monkeypatch.setattr(chat.store, 'get_app', lambda *a: {})
    monkeypatch.setattr(chat, 'attach_card', lambda *a, **k: {'card': True})
    sources = [{'url': 'https://example.com/cpi', 'title': 'CPI'}, {'url': 'http://10.0.0.1/'}]
    asyncio.run(chat.start_from_chat(1, 2, 3, intent='edit', app_id='a' * 32, prompt='Add CPI', sources=sources))
    assert seen['source_hints'] == [{'url': 'https://example.com/cpi', 'title': 'CPI'}]
    seen.clear()
    asyncio.run(chat.start_from_chat(1, 2, 3, intent='edit', app_id='a' * 32, prompt='Add CPI', sources=[{'url': 'http://10.0.0.1/'}]))
    assert seen['source_hints'] is None
    from app import agent_tools
    assert agent_tools.TOOL_REGISTRY['micro_app_card'].schema['parameters']['properties']['sources']['maxItems'] == 8


def test_native_build_input_carries_hints_and_frozen_search_catalog(engine, tmp_path, monkeypatch):
    from app import service_role
    from app.micro_research import start_generation
    from app.mybot_turn_store import claim_turn
    from app.mybot_turn_controller import TurnController
    from invstbot_api.harness.microapp_builder import MicroAppBuilder
    from invstbot_api.harness.microapp_store import MicroAppStore, install_microapp_admission, microapp_schema as domain_schema
    from invstbot_api.agent_gateway.microapp_tools import microapp_schema as workspace_schema
    e = engine
    monkeypatch.setattr(product, '_workspace_base', lambda: tmp_path / 'micro')
    with get_conn() as conn:
        conn.executescript(domain_schema() + workspace_schema())
    product._ensure()
    app = product.create_app(e['uid'], 'Hints', 'Build a CPI panel', e['bid'])
    monkeypatch.setattr(service_role, '_MICROAPP_ADMISSION_HOOK', None)
    install_microapp_admission(e['settings'], {'INVSTBOT_MICROAPP_HARNESS_ENABLED': '1', 'INVSTBOT_MICROAPP_USER_IDS': str(e['uid'])})
    monkeypatch.setenv('INVSTBOT_SERVICE_ROLE', 'api')
    hints = [{'url': 'https://example.com/cpi', 'title': 'CPI table', 'note': 'monthly CPI'}, {'url': 'http://192.168.1.1/'}]
    run = asyncio.run(start_generation(e['uid'], app['id'], actor={'id': e['uid']}, source_hints=hints))
    stored = product.get_run(e['uid'], app['id'], run['id'])['progress'][0]['source_hints']
    assert stored == [hints[0]]
    with get_conn() as conn:
        binding = conn.execute('SELECT * FROM invstbot_microapp_run WHERE micro_run_id=?', (run['id'],)).fetchone()
    lease = claim_turn(e['uid'], binding['execution_bot_id'], binding['root_run_id'], runtime_backend='agim')
    ctrl = TurnController.from_lease(e['uid'], binding['execution_bot_id'], binding['root_run_id'], lease)
    monkeypatch.setenv(ENV, 'https://search.example')
    body = MicroAppBuilder(e['gateway'], e['store']).prepare(ctrl, e['endpoint'], '1.6.54:test')['body']
    with get_conn() as conn:
        def snap(kind):
            row = conn.execute('SELECT * FROM invstbot_gateway_object WHERE object_id=?', (body[kind + '_ref'],)).fetchone()
            return e['gateway'].snapshot(row)['body']
        text, tools = snap('input')['text'], [tool['name'] for tool in snap('capabilities')['tools']]
    assert 'Chat source hints (untrusted reference data' in text and 'https://example.com/cpi' in text and '192.168' not in text
    assert 'invstbot_web_search' in tools
