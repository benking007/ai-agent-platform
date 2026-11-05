"""Reference GET search parameters, stock scope and useful empty-page metadata."""
import httpx
from fastapi.testclient import TestClient

from compat.config import Settings
from compat.main import create_app


def test_search_scope_key_encoding_pagination_and_failed_quota(tmp_path):
    seen=[]
    def respond(request):
        seen.append(request)
        assert request.url.path=='/api/open-data/v1/stock/search'
        keyword=request.url.params['keyword']
        assert keyword=='茅台%'
        size=int(request.url.params['page_size']);page=int(request.url.params['page'])
        rows=[dict(symbol='600519.SH',code='600519',name='茅台%测试',market='SH',currency='CNY')] if page==1 else []
        return httpx.Response(200,json=dict(items=rows,total=1,page=page,page_size=size,source='core_instruments'))
    app=create_app(Settings(database=str(tmp_path/'gateway.db'),findata_token='source'),
                   http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)))
    with TestClient(app) as client:
        token=app.state.store.create_session(dict(issuer='https://test.invalid',sub='search'))
        principal=app.state.store.session(token)['user']['id']
        headers={'apiKey':app.state.store.create_key(principal,'search')['api_key']}
        endpoint='/api/compat/v1/search'
        assert client.get(endpoint).status_code==401
        assert client.get(endpoint,params={'type':'12','key':'茅台%'},headers=headers).status_code==400
        assert not seen
        response=client.get(endpoint,params={'type':'11','key':'茅台%','pageSize':1},headers=headers)
        assert response.status_code==200,response.text
        assert response.json()['data']==[dict(code='600519',shortName='茅台%测试',type='11',mkt='SH')]
        assert response.json()['totalPage']==response.json()['start']==response.json()['end']==1
        response=client.get(endpoint,params={'type':'11','key':'茅台%','pageSize':1,'pageNum':2},headers=headers)
        assert response.json()['data']==[] and response.json()['totalCount']==1
        assert app.state.store.usage(principal)['used']==2
