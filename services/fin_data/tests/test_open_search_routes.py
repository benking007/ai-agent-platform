"""Search count/filter/page share the same governed universe and literal keyword."""
from __future__ import annotations

from contextlib import closing

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.db_connection import get_connection
from routes import open_search_routes as routes


def test_literal_keyword_same_total_and_governance(tmp_path,monkeypatch):
    path=str(tmp_path/'search.db')
    with closing(get_connection(db_path=path)) as conn:
        conn.executescript('''
        CREATE TABLE core_instruments(symbol TEXT,code TEXT,name TEXT,market TEXT,currency TEXT,
          instrument_type TEXT,governance_flag TEXT,is_index INT);
        INSERT INTO core_instruments VALUES('600519.SH','600519','茅台','SH','CNY','equity','active',0);
        INSERT INTO core_instruments VALUES('600520.SH','600520','茅台%测试','SH','CNY','equity','active',0);
        INSERT INTO core_instruments VALUES('600521.SH','600521','茅台隔离','SH','CNY','equity','quarantine',0);
        INSERT INTO core_instruments VALUES('600522.SH','600522','茅台指数','SH','CNY','index','active',1);
        INSERT INTO core_instruments VALUES('900901.SH','900901','茅台B股','SH','USD','equity','active',0);
        ''')
        conn.commit()
    monkeypatch.setattr(routes,'get_connection',lambda:get_connection(db_path=path))
    monkeypatch.setattr(routes,'is_mysql',lambda:False)
    app=FastAPI();app.include_router(routes.router)
    with TestClient(app) as client:
        endpoint='/api/open-data/v1/stock/search'
        data=client.get(endpoint,params={'keyword':'茅台','page_size':1,'page':2}).json()
        assert data['total']==2 and data['items'][0]['code']=='600520'
        data=client.get(endpoint,params={'keyword':'%'}).json()
        assert data['total']==1 and data['items'][0]['name']=='茅台%测试'
        assert client.get(endpoint,params={'keyword':"' OR 1=1 --"}).json()['total']==0
        assert client.get(endpoint,params={'keyword':'茅台','page_size':1,'page':3}).json()['items']==[]
