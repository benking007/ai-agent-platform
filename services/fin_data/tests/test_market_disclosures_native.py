"""Complete provider paging, immutable issuer coverage and literal PDF excerpts."""
from contextlib import closing
import importlib.util,json
from pathlib import Path
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from core.db_connection import get_connection
from core import open_market_disclosures as events
from core import open_announcement_catalog as catalog
from routes.open_market_disclosure_routes import router

spec=importlib.util.spec_from_file_location('issuer_event_fixture',Path(__file__).with_name('test_open_market_products.py'))
fixture=importlib.util.module_from_spec(spec);spec.loader.exec_module(fixture)
source=fixture.source


def provider_row(i=1,title='关于收到行政处罚决定书的公告',symbol='000001.SZ'):
    return {'ts_code':symbol,'ann_date':'20261030','title':title,'url':f'http://static.cninfo.com.cn/finalpage/2026-10-30/{1200000000+i}.PDF'}


def test_catalog_paging_complete_to_short_page_and_exact_issuer_manifest(source):
    _,path=source;seen=[]
    def call(api,**kw):
        seen.append((api,kw['offset']))
        return [provider_row(i) for i in range(1000)] if kw['offset']==0 else [provider_row(1000)]
    with closing(get_connection(db_path=path)) as conn:
        catalog.migrate(conn);result=catalog.collect(conn,'2026-10-30',call=call)
        assert result['rows']==1001 and seen==[('anns_d',0),('anns_d',1000)]
        rows=catalog.read(conn,'000001.SZ','2026-10-30','2026-10-30')
        assert len(rows)==1001 and all(row['url'].startswith('https://') for row in rows)
        conn.execute('DELETE FROM open_announcement_catalog_fact WHERE record_key=%s',(rows[-1]['record_key'],));conn.commit()
        with pytest.raises(LookupError):catalog.read(conn,'000001.SZ','2026-10-30','2026-10-30')


def test_catalog_never_marks_repeated_or_unmapped_provider_page_complete(source):
    _,path=source
    with closing(get_connection(db_path=path)) as conn:
        catalog.migrate(conn)
        with pytest.raises(ValueError,match='ignored pagination'):catalog.collect(conn,'2026-10-30',call=lambda *a,**k:[provider_row(i) for i in range(1000)])
        assert conn.execute('SELECT COUNT(*) n FROM open_announcement_catalog_batch').fetchone()['n']==0
        with pytest.raises(ValueError,match='master refresh'):catalog.collect(conn,'2026-10-30',call=lambda *a,**k:[provider_row(symbol='600999.SH')])
        catalog.collect(conn,'2026-10-30',call=lambda *a,**k:[])
        assert catalog.read(conn,'000001.SZ','2026-10-30','2026-10-30')==[]
        with pytest.raises(LookupError):catalog.read(conn,'000001.SZ','2026-10-29','2026-10-30')


@pytest.mark.parametrize('number,title',[(95,'收到行政处罚决定书'),(96,'签订重大合同'),(98,'涉及诉讼进展'),(108,'关联交易进展'),(117,'股份被司法冻结'),(120,'吸收合并方案'),(121,'要约收购报告')])
def test_literal_official_disclosure_fact_not_invented_amount_or_party(source,monkeypatch,number,title):
    _,path=source;full_title='关于'+title+'的公告'
    literal='证券代码：000001 证券简称：平安银行\n'+full_title+'\n'+('本公告保留发行人披露原文，不改变原始事实。'*12)
    from open_products import announcement_archive
    monkeypatch.setattr(announcement_archive,'extract',lambda raw:literal)
    with closing(get_connection(db_path=path)) as conn:
        catalog.migrate(conn);catalog.collect(conn,'2026-10-30',call=lambda *a,**k:[provider_row(title=full_title)])
        result=events.collect(conn,number,'000001.SZ','2026-10-30','2026-10-30',download=lambda url:b'%PDF-test-double')
        assert result['rows']==1 and result['catalog_rows']==1
    app=FastAPI();app.include_router(router)
    with TestClient(app) as client:
        response=client.get('/api/open-data/v1/market-events/'+str(number),params={'query_json':json.dumps({'stockCode':'000001','beginDate':'2026-10-30','endDate':'2026-10-30'})})
        assert response.status_code==200,response.text
        row=response.json()['items'][0]
        assert row['stockCode']=='000001' and literal in row.values()
        assert all(key not in row for key in ('amount','penaltyAmount','counterpartyName','isTerminated','firstPublishDate'))
        with pytest.raises(ValueError,match='issuer header'):events.extract(number,{'symbol':'000001.SZ','title':full_title,'publish_date':'2026-10-30','url':'https://static.cninfo.com.cn/1.pdf','ann_id':'1'},literal.replace('000001','600519'),b'%PDF-wrong-issuer')


def test_refresh_reuses_immutable_document_but_expiry_uses_real_catalog_observation(source,monkeypatch):
    import time
    from open_products import announcement_archive
    _,path=source;title='关于收到行政处罚决定书的公告'
    literal='证券代码：000001 证券简称：平安银行\n'+title+'\n'+('发行人原始披露。'*30)
    monkeypatch.setattr(announcement_archive,'extract',lambda _:literal);downloads=[]
    with closing(get_connection(db_path=path)) as conn:
        catalog.migrate(conn);catalog.collect(conn,'2026-10-30',call=lambda *a,**k:[provider_row(title=title)])
        stamp=time.time()-1000;conn.execute('UPDATE open_announcement_catalog_batch SET captured_at=%s',(stamp,));conn.commit()
        one=events.collect(conn,95,'000001.SZ','2026-10-30','2026-10-30',download=lambda url:downloads.append(url) or b'%PDF-original')
        two=events.collect(conn,95,'000001.SZ','2026-10-30','2026-10-30',download=lambda url:pytest.fail('unchanged immutable PDF downloaded twice'))
        assert len(downloads)==1 and one['observed_at']==two['observed_at']==stamp
        assert 'valid_until' not in two
        aged_stamp=time.time()-172900
        conn.execute('UPDATE open_announcement_catalog_batch SET captured_at=%s',(aged_stamp,));conn.commit()
        aged=events.collect(conn,95,'000001.SZ','2026-10-30','2026-10-30',download=lambda url:pytest.fail('unchanged catalog must not download again'))
        assert aged['observed_at']==aged_stamp


def test_deleted_entire_issuer_scope_and_facts_does_not_become_genuine_zero(source):
    _,path=source
    with closing(get_connection(db_path=path)) as conn:
        catalog.migrate(conn);catalog.collect(conn,'2026-10-30',call=lambda *a,**k:[provider_row()])
        conn.execute('DELETE FROM open_announcement_catalog_scope');conn.execute('DELETE FROM open_announcement_catalog_fact');conn.commit()
        with pytest.raises(LookupError,match='scope inventory'):catalog.read(conn,'000001.SZ','2026-10-30','2026-10-30')
