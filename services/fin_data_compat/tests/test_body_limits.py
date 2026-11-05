"""Oversized requests must be rejected and release reserved account quota."""
import httpx
import pytest
from fastapi.testclient import TestClient
from compat.config import Settings
from compat.main import create_app


@pytest.mark.parametrize('chunked',[False,True])
def test_oversized_json_never_reaches_source_and_never_charges(tmp_path,chunked):
    def source(request):raise AssertionError('oversized request reached provider')
    app=create_app(Settings(database=str(tmp_path/'body.sqlite')),http_client=httpx.AsyncClient(transport=httpx.MockTransport(source)))
    with TestClient(app) as client:
        session=app.state.store.create_session({'issuer':'test','sub':'a'})
        principal=app.state.store.session(session)['user']['id'];key=app.state.store.create_key(principal,'x')
        headers={'apiKey':key['api_key'],'Content-Type':'application/json'}
        content=iter([b'{"stockCode":"',b'x'*520000,b'"}']) if chunked else b'x'*520000
        response=client.post('/api/compat/v1/stock/basic-info',headers=headers,content=content)
        assert response.status_code==413,response.text
        assert response.json()['code']==40001
        usage=app.state.store.usage(principal)
        assert usage['used']==0 and usage['reserved']==0
