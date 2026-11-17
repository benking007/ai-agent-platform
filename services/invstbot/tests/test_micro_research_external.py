"""SSRF, socket-time DNS pinning, bounded SSE and admin-owned MCP tools."""
import asyncio
import json
import socket
import httpx
import pytest
from fastapi import HTTPException
from app import micro_research_external as ex

def run(value): return asyncio.run(value)
def client_for(handler): return httpx.AsyncClient(transport=httpx.MockTransport(handler),follow_redirects=False)

@pytest.mark.parametrize('url',['http://127.0.0.1/','http://[::1]/','http://169.254.169.254/latest/meta-data/','http://10.0.0.1/','http://192.168.0.1/','http://172.20.0.1/','http://100.100.100.200/','http://localhost/','http://x.local/','https://example.com:8080/','file:///etc/passwd','ftp://example.com/a','https://u:p@example.com/','http://example.com/#x','https://example.com\\@127.0.0.1/','https://example.com/\r\nX: y','http://[::ffff:127.0.0.1]/','http://[64:ff9b::7f00:1]/','http://[2002:7f00:1::]/','http://[2001::1]/'])
def test_private_urls(url):
    with pytest.raises(ex.ExternalPolicyError): ex.validate_public_url(url)

@pytest.mark.parametrize('url',['https://example.com/','https://8.8.8.8/','https://[2606:4700:4700::1111]/'])
def test_public_urls(url): assert ex.validate_public_url(url)==url

def test_dns_mixed_private_answers(monkeypatch):
    async def check():
        async def lookup(host,port,**kw): return [(socket.AF_INET,socket.SOCK_STREAM,6,'',('93.184.216.34',port)),(socket.AF_INET,socket.SOCK_STREAM,6,'',('127.0.0.1',port))]
        monkeypatch.setattr(asyncio.get_running_loop(),'getaddrinfo',lookup)
        with pytest.raises(ex.ExternalPolicyError): await ex.public_addresses('example.com',443)
    run(check())

def test_ambiguous_ip_dns_is_private():
    with pytest.raises(ex.ExternalPolicyError): run(ex.public_addresses('127.1',80))

def test_socket_peer_pinned_after_dns(monkeypatch):
    from httpcore._backends.auto import AutoBackend
    calls=[]
    async def lookup(host,port): calls.append(('dns',host,port));return ['93.184.216.34']
    async def connect(self,host,port,**kwargs): calls.append(('socket',host,port));return 'stream'
    monkeypatch.setattr(ex,'public_addresses',lookup);monkeypatch.setattr(AutoBackend,'connect_tcp',connect)
    async def check():
        async with ex.public_client() as client:
            backend=client._transport._pool._network_backend
            assert await backend.connect_tcp('example.com',443)=='stream'
            with pytest.raises(ex.ExternalPolicyError): await backend.connect_tcp('example.com',8080)
            with pytest.raises(ex.ExternalPolicyError): await backend.connect_unix_socket('/tmp/a')
    run(check());assert calls==[('dns','example.com',443),('socket','93.184.216.34',443)]

def test_redirect_revalidated_and_post_never_redirects():
    async def check():
        async with client_for(lambda req:httpx.Response(302,headers={'Location':'http://127.0.0.1/private'})) as client:
            with pytest.raises(ex.ExternalPolicyError,match='private_destination'): await ex.bounded_request(client,'GET','https://example.com/')
            with pytest.raises(ex.ExternalPolicyError,match='redirect_not_allowed'): await ex.bounded_request(client,'POST','https://example.com/',headers={'Authorization':'Bearer test'})
        seen=[]
        def handler(req):
            seen.append(str(req.url));return httpx.Response(302,headers={'Location':'/next'}) if len(seen)==1 else httpx.Response(200,text='ok')
        async with client_for(handler) as client: assert (await ex.bounded_request(client,'GET','https://example.com/'))[2:]==(b'ok','https://example.com/next')
        assert seen==['https://example.com/','https://example.com/next']
    run(check())

class Chunks(httpx.AsyncByteStream):
    def __init__(self,chunks,hang=False): self.chunks=chunks;self.hang=hang;self.closed=False
    async def __aiter__(self):
        for part in self.chunks: yield part
        if self.hang: await asyncio.sleep(60)
    async def aclose(self): self.closed=True

def test_bounded_body_and_compression(monkeypatch):
    async def check():
        monkeypatch.setattr(ex,'MAX_BODY',100)
        async with client_for(lambda req:httpx.Response(200,stream=Chunks([b'x'*101]))) as client:
            with pytest.raises(ex.ExternalPolicyError,match='external_response_too_large'): await ex.bounded_request(client,'GET','https://example.com/')
        def compressed(req):
            assert req.headers['accept-encoding']=='identity'
            return httpx.Response(200,headers={'content-encoding':'gzip'},stream=Chunks([b'not decoded']))
        async with client_for(compressed) as client:
            with pytest.raises(ex.ExternalPolicyError,match='external_compression_not_supported'): await ex.bounded_request(client,'GET','https://example.com/')
    run(check())

def test_sse_finishes_before_eof():
    stream=Chunks([b': heartbeat\n\n',b'data: {"jsonrpc":"2.0","id":2,"result":{"content":[]}}\n\n'],hang=True)
    async def check():
        async with client_for(lambda req:httpx.Response(200,headers={'content-type':'text/event-stream'},stream=stream)) as client:
            response=await asyncio.wait_for(ex.bounded_request(client,'POST','https://example.com/',rpc_id=2),1)
            assert ex._rpc_payload(response[2],2)=={'content':[]}
    run(check());assert stream.closed

@pytest.mark.parametrize('data',[b'{"jsonrpc":"2.0","id":true,"result":{}}',b'{"id":1,"result":{}}',b'{"jsonrpc":"2.0","id":2,"result":{}}',b'{"jsonrpc":"2.0","id":1,"error":{"message":"secret"}}',b'{"jsonrpc":"2.0","id":1,"result":[]}'])
def test_rpc_exact_integer_id_protocol_result(data):
    with pytest.raises(ex.ExternalPolicyError): ex._rpc_payload(data,1)

def configured(monkeypatch):
    monkeypatch.setenv('MYBOT_MICRO_MCP_SERVERS',json.dumps({'public':{'name':'Research','url':'https://example.com/mcp','public_data':True,'read_only_tools':['quote','search'],'bearer_env':'MICRO_TEST_SECRET'},'private':{'url':'https://private.example.com/','public_data':False,'read_only_tools':['read']},'unreviewed':{'url':'https://example.com/','public_data':True,'tools':['trade']}}))
    monkeypatch.setenv('MICRO_TEST_SECRET','real-fake-token')

def test_admin_inventory_no_endpoints_or_secrets(monkeypatch):
    configured(monkeypatch);result=run(ex.read_mcp({'action':'list'}))
    assert result=={'servers':[{'id':'public','name':'Research','tools':['quote','search']}]}
    assert 'real-fake-token' not in json.dumps(result) and 'url' not in json.dumps(result)
    for params in ({'server':'private','tool':'read'},{'server':'public','tool':'trade'},{'server':'public','tool':'quote','url':'https://evil.example/'},{'server':'unknown','tool':'quote'}):
        with pytest.raises(ex.ExternalPolicyError): run(ex.read_mcp(params))

def test_mcp_handshake_secret_redaction_and_content_filter(monkeypatch):
    configured(monkeypatch);seen=[]
    def handler(req):
        body=json.loads(req.content);seen.append(body);assert req.headers['authorization']=='Bearer real-fake-token'
        if body['method']=='initialize': return httpx.Response(200,json={'jsonrpc':'2.0','id':1,'result':{'protocolVersion':'2025-03-26'}},headers={'mcp-session-id':'session-secret'})
        assert req.headers['mcp-session-id']=='session-secret' and req.headers['mcp-protocol-version']=='2025-03-26'
        if body['method']=='notifications/initialized': return httpx.Response(202)
        assert body['method']=='tools/call' and body['params']['name']=='quote'
        return httpx.Response(200,json={'jsonrpc':'2.0','id':2,'result':{'content':[{'type':'text','text':'Bearer real-fake-token and session-secret'},{'type':'image','data':'xyz'},{'type':'resource','resource':{'uri':'file:///secret'}}]}})
    monkeypatch.setattr(ex,'public_client',lambda:client_for(handler))
    assert run(ex.read_mcp({'server':'public','tool':'quote','arguments':{'symbol':'600036'}}))['content']==[{'type':'text','text':'Bearer [redacted] and [redacted]'}]
    assert [r['method'] for r in seen]==['initialize','notifications/initialized','tools/call']

def test_remote_inventory_filtered_to_approved(monkeypatch):
    configured(monkeypatch)
    def handler(req):
        body=json.loads(req.content)
        if body['method']=='initialize': return httpx.Response(200,json={'jsonrpc':'2.0','id':1,'result':{}})
        if body['method']=='notifications/initialized': return httpx.Response(202)
        return httpx.Response(200,json={'jsonrpc':'2.0','id':2,'result':{'tools':[{'name':'quote','description':'Read quote','inputSchema':{'type':'object'},'credentials':'secret'},{'name':'trade','description':'Place order'}]}})
    monkeypatch.setattr(ex,'public_client',lambda:client_for(handler))
    result=run(ex.read_mcp({'action':'list','server':'public'}));assert [t['name'] for t in result['tools']]==['quote'];assert 'credentials' not in result['tools'][0]

def test_remote_inventory_follows_cursor_and_deduplicates_approved_tools(monkeypatch):
    configured(monkeypatch)
    seen = []
    def handler(req):
        body = json.loads(req.content)
        if body['method'] == 'initialize':
            return httpx.Response(200, json={'jsonrpc': '2.0', 'id': 1, 'result': {}})
        if body['method'] == 'notifications/initialized':
            return httpx.Response(202)
        seen.append((body['id'], body['params']))
        if body['id'] == 2:
            page = {'tools': [{'name': 'quote'}, {'name': 'trade'}], 'nextCursor': 'page-two'}
        else:
            page = {'tools': [{'name': 'quote'}, {'name': 'search', 'description': 'real-fake-token'}]}
        return httpx.Response(200, json={'jsonrpc': '2.0', 'id': body['id'], 'result': page})
    monkeypatch.setattr(ex, 'public_client', lambda: client_for(handler))
    result = run(ex.read_mcp({'action': 'list', 'server': 'public'}))
    assert seen == [(2, {}), (3, {'cursor': 'page-two'})]
    assert result == {'server': 'public', 'tools': [{'name': 'quote'}, {'name': 'search', 'description': '[redacted]'}]}

@pytest.mark.parametrize('repeated', [False, True])
def test_remote_inventory_bounds_cursor_walk(monkeypatch, repeated):
    configured(monkeypatch)
    ids = []
    def handler(req):
        body = json.loads(req.content)
        if body['method'] == 'initialize':
            return httpx.Response(200, json={'jsonrpc': '2.0', 'id': 1, 'result': {}})
        if body['method'] == 'notifications/initialized':
            return httpx.Response(202)
        ids.append(body['id'])
        page = {'tools': [{'name': 'quote'}], 'nextCursor': 'same' if repeated else str(body['id'])}
        return httpx.Response(200, json={'jsonrpc': '2.0', 'id': body['id'], 'result': page})
    monkeypatch.setattr(ex, 'public_client', lambda: client_for(handler))
    assert run(ex.read_mcp({'action': 'list', 'server': 'public'})) == {
        'server': 'public', 'tools': [{'name': 'quote'}], 'truncated': True,
    }
    assert ids == ([2, 3] if repeated else [2, 3, 4, 5, 6])

def test_remote_inventory_bounds_aggregate_discovery_bytes(monkeypatch):
    configured(monkeypatch)
    monkeypatch.setattr(ex, '_MAX_MCP_DISCOVERY_BYTES', 100)

    def handler(req):
        body = json.loads(req.content)
        if body['method'] == 'initialize':
            return httpx.Response(200, json={'jsonrpc': '2.0', 'id': 1, 'result': {}})
        if body['method'] == 'notifications/initialized':
            return httpx.Response(202)
        page = ({'tools': [{'name': 'quote'}], 'nextCursor': 'more'} if body['id'] == 2
                else {'tools': [{'name': 'search', 'description': '中' * 30}]})
        return httpx.Response(200, json={'jsonrpc': '2.0', 'id': body['id'], 'result': page})

    monkeypatch.setattr(ex, 'public_client', lambda: client_for(handler))
    assert run(ex.read_mcp({'action': 'list', 'server': 'public'})) == {
        'server': 'public', 'tools': [{'name': 'quote'}], 'truncated': True,
    }

def test_bearer_requires_https(monkeypatch):
    monkeypatch.setenv('MYBOT_MICRO_MCP_SERVERS',json.dumps({'p':{'url':'http://example.com/mcp','public_data':True,'read_only_tools':['read'],'bearer_env':'MICRO_TEST_SECRET'}}));monkeypatch.setenv('MICRO_TEST_SECRET','fake')
    with pytest.raises(ex.ExternalPolicyError,match='mcp_requires_https'): run(ex.read_mcp({'server':'p','tool':'read'}))

def test_external_exception_not_disclosed(monkeypatch):
    async def broken(params): raise RuntimeError('internal endpoint bearer secret')
    monkeypatch.setattr(ex,'read_mcp',broken)
    with pytest.raises(HTTPException) as caught: run(ex.query_external_data('mcp_read',{}))
    assert caught.value.status_code==502 and 'secret' not in str(caught.value.detail)

def test_web_invalid_parameters_before_browser():
    for params in ({'url':'https://example.com/','script':'x'},{'url':'http://127.0.0.1/'},{'url':'https://example.com/','wait_ms':True},{'url':'https://example.com/','selector':''}):
        with pytest.raises(ex.ExternalPolicyError): run(ex.read_web(params))


def test_web_broker_offline_network_readonly_and_environment(monkeypatch):
    import sys
    from types import ModuleType, SimpleNamespace
    from unittest.mock import AsyncMock
    calls=[];fulfilled=[];aborted=[];options={}
    class Route:
        def __init__(self,url,method='GET',kind='document'):
            self.request=SimpleNamespace(url=url,method=method,resource_type=kind)
        async def abort(self): aborted.append(self.request.url)
        async def fulfill(self,**kwargs): fulfilled.append(kwargs)
    class Context:
        async def close(self): pass
        async def route(self,pattern,handler): self.broker=handler
        async def route_web_socket(self,pattern,handler): options['websocket_blocked']=True
        async def new_page(self): return Page(self.broker)
    class Page:
        def __init__(self,broker): self.broker=broker
        def set_default_timeout(self,value): pass
        async def goto(self,url,**kwargs):
            self.url=url
            await self.broker(Route(url))
            await self.broker(Route('https://example.com/post','POST'))
            await self.broker(Route('https://example.com/image',kind='image'))
            await self.broker(Route('http://127.0.0.1/private'))
        async def wait_for_timeout(self,value): pass
        def locator(self,selector): return SimpleNamespace(first=SimpleNamespace(inner_text=AsyncMock(return_value='Readable public page')))
        async def title(self): return 'Research'
    class Browser:
        async def new_context(self,**kwargs): options['context']=kwargs;return Context()
        async def close(self): options['closed']=True
    async def launch(**kwargs): options['launch']=kwargs;return Browser()
    class Runtime:
        async def __aenter__(self): return SimpleNamespace(chromium=SimpleNamespace(launch=launch))
        async def __aexit__(self,*args): pass
    def remote(req):
        calls.append(req);return httpx.Response(200,content=b'<body>Readable</body>',headers={'content-type':'text/html','set-cookie':'private=secret','authorization':'secret'})
    browser_api = ModuleType('playwright.async_api')
    browser_api.async_playwright = Runtime
    monkeypatch.setitem(sys.modules, 'playwright', ModuleType('playwright'))
    monkeypatch.setitem(sys.modules, 'playwright.async_api', browser_api)
    monkeypatch.setattr(ex,'browser_preflight',lambda:{'ok':True})
    monkeypatch.setattr(ex,'public_client',lambda:client_for(remote))
    monkeypatch.setenv('MICRO_FAKE_SECRET','must-not-reach-browser')
    monkeypatch.setattr(ex.os,'geteuid',lambda:1000)
    result=run(ex.read_web({'url':'https://example.com/','wait_ms':0}))
    assert result['text']=='Readable public page'
    assert options['launch']['chromium_sandbox'] is True and 'MICRO_FAKE_SECRET' not in options['launch']['env']
    assert options['context']['offline'] is True and options['context']['service_workers']=='block'
    assert options['websocket_blocked'] and options['closed']
    assert [str(req.url) for req in calls]==['https://example.com/']
    assert len(aborted)==3 and len(fulfilled)==1
    assert fulfilled[0]['headers']=={'content-type':'text/html'}


def test_real_headless_web_offline_broker(monkeypatch):
    import os
    if os.getenv('MICRO_BROWSER_INTEGRATION')!='1': pytest.skip('opt-in real sandboxed Chromium integration')
    seen=[]
    html='''<!doctype html><title>Public research</title><body><h1>Public research</h1><p id="result">Loading</p><script>
    fetch('https://example.com/data').then(r=>r.json()).then(d=>document.querySelector('#result').textContent=d.message);
    fetch('http://127.0.0.1/private').catch(()=>{});
    fetch('https://example.com/post',{method:'POST'}).catch(()=>{});
    </script></body>'''
    def remote(req):
        seen.append(str(req.url))
        if req.url.path=='/data': return httpx.Response(200,json={'message':'Browser executed through read-only broker'})
        return httpx.Response(200,text=html,headers={'content-type':'text/html'})
    monkeypatch.setattr(ex,'public_client',lambda:client_for(remote))
    result=run(ex.read_web({'url':'https://example.com/','wait_ms':500}))
    assert 'Browser executed through read-only broker' in result['text']
    assert set(seen)=={'https://example.com/','https://example.com/data'}


def test_real_headless_redirect_preserves_relative_resource_base(monkeypatch):
    import os
    if os.getenv('MICRO_BROWSER_INTEGRATION')!='1': pytest.skip('opt-in real sandboxed Chromium integration')
    seen=[]
    target='https://example.org/reports/current/index.html'
    html='''<!doctype html><title>Redirected research</title><body><h1>Research</h1><p id="result">Loading</p><script src="./app.js"></script></body>'''
    script="fetch('./data.json').then(r=>r.json()).then(d=>document.querySelector('#result').textContent=d.message);"
    def remote(req):
        seen.append(str(req.url))
        if str(req.url)=='https://example.com/start': return httpx.Response(302,headers={'location':target})
        if str(req.url)==target: return httpx.Response(200,text=html,headers={'content-type':'text/html'})
        if str(req.url)=='https://example.org/reports/current/app.js': return httpx.Response(200,text=script,headers={'content-type':'application/javascript'})
        if str(req.url)=='https://example.org/reports/current/data.json': return httpx.Response(200,json={'message':'Relative script and fetch use final host and path'})
        return httpx.Response(404)
    monkeypatch.setattr(ex,'public_client',lambda:client_for(remote))
    result=run(ex.read_web({'url':'https://example.com/start','wait_ms':500}))
    assert result['url']==target
    assert 'Relative script and fetch use final host and path' in result['text']
    assert 'https://example.org/reports/current/app.js' in seen
    assert 'https://example.org/reports/current/data.json' in seen
    assert 'https://example.com/app.js' not in seen
