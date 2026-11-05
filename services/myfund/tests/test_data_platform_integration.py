"""Real issuer and gateway exchange, with only market source HTTP isolated."""
from pathlib import Path
import sys
from urllib.parse import parse_qs, urlsplit

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / 'fin_data_compat'))

from app import config
from app.auth import create_token
from app.data_platform_sso import router as issuer_router
from app.db import get_conn, init_db
from compat.config import Settings
from compat.main import create_app


def test_real_sso_key_data_rotation_and_account_quota(tmp_path, monkeypatch):
    issuer_origin='https://invstbot.example.test'
    portal_origin='https://api.example.test'
    secret='test-only-integrated-platform-client-secret'
    for name,value in {
        'DB_ENGINE':'sqlite','DB_PATH':str(tmp_path/'accounts.db'),
        'JWT_SECRET':'test-only-issuer-jwt-signing-secret-strong',
        'DATA_PLATFORM_CLIENT_ID':'api-docs','DATA_PLATFORM_CLIENT_SECRET':secret,
        'DATA_PLATFORM_REDIRECT_URI':portal_origin+'/console-api/callback',
        'MYBOT_WEB_PUBLIC_ORIGIN':issuer_origin,
    }.items():
        monkeypatch.setattr(config,name,value)
    init_db()
    with get_conn() as conn:
        conn.execute('INSERT INTO user(username,password_hash,email) VALUES(?,?,?)',('developer','unused','test@example.test'))
    token=create_token(1,'developer')
    issuer=FastAPI()
    issuer.include_router(issuer_router)
    calls=[]

    class ConnectedTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            if request.url.host=='invstbot.example.test':
                return await httpx.ASGITransport(app=issuer).handle_async_request(request)
            calls.append(request)
            assert request.url.host=='market.example.test'
            assert request.headers['X-Fin-Data-Token']=='test-source-credential'
            assert 'apiKey' not in request.headers
            return httpx.Response(200,json={'items':[{'symbol':'000001.SZ','code':'000001','name':'银行',
                                                     'market':'SZ','exchange':'SZSE','list_date':'1991-04-03'}],
                                              'total':1,'source':'core_instruments','page':1,'page_size':100})

    upstream=httpx.AsyncClient(transport=ConnectedTransport())
    settings=Settings(database=str(tmp_path/'platform.db'),public_origin=portal_origin,
                      sso_origin=issuer_origin,sso_api_origin=issuer_origin,client_secret=secret,
                      findata_url='https://market.example.test',findata_token='test-source-credential',daily_limit=1)
    gateway=create_app(settings,http_client=upstream)
    with TestClient(gateway,base_url=portal_origin) as browser, TestClient(issuer,base_url=issuer_origin) as main:
        start=browser.get('/console-api/login',follow_redirects=False)
        assert start.status_code==302
        query=parse_qs(urlsplit(start.headers['location']).query)
        body={key:value[0] for key,value in query.items()}
        grant=main.post('/api/auth/data-platform/authorize',json=body,headers={'Authorization':'Bearer '+token})
        assert grant.status_code==200,grant.text
        redirect=grant.json()['redirect_url']
        assert token not in redirect
        callback=browser.get(redirect,follow_redirects=False)
        assert callback.status_code==302,callback.text
        assert callback.headers['location']=='/console'
        assert browser.get(redirect,follow_redirects=False).status_code==400
        session=browser.get('/console-api/session').json()
        assert session['user']['email']=='test@example.test'
        csrf={'X-CSRF-Token':session['csrf_token'],'Origin':portal_origin}
        assert browser.post('/console-api/keys',json={'name':'invalid'}).status_code==403
        created=browser.post('/console-api/keys',json={'name':'Integration'},headers=csrf)
        assert created.status_code==200,created.text
        first=created.json()
        old=first['api_key']
        assert old not in browser.get('/console-api/keys').text
        path='/api/compat/v1/stock/basic-info'
        data=browser.post(path,json={'stockCode':'000001'},headers={'apiKey':old})
        assert data.status_code==200,data.text
        assert data.json()['data'][0]['exchangeCode']=='SZ'
        assert browser.get('/console-api/usage').json()['used']==1
        rotation=browser.post('/console-api/keys/'+first['key']['id']+'/rotate',json={'grace_hours':0},headers=csrf)
        assert rotation.status_code==200,rotation.text
        new=rotation.json()
        assert browser.post(path,json={'stockCode':'000001'},headers={'apiKey':old}).status_code==401
        assert browser.post(path,json={'stockCode':'000001'},headers={'apiKey':new['api_key']}).json()['code']==42902
        assert browser.delete('/console-api/keys/'+new['key']['id'],headers=csrf).status_code==200
        assert browser.post(path,json={'stockCode':'000001'},headers={'apiKey':new['api_key']}).status_code==401
        assert len(calls)==1
