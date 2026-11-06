"""Official raw documents, original units and end-to-end local publication."""
import json
from pathlib import Path
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from core.db_connection import get_connection
from open_products import remaining_macro_parsers as p,remaining_worker as w,supplementary_cache as cache
from open_products import announcement_archive as a
from routes import open_remaining_text_routes as text_route

ROOT=Path(__file__).parent/'fixtures/remaining_public'

@pytest.fixture
def local(tmp_path):
    conn=get_connection(db_path=str(tmp_path/'native.db'));cache.initialize(conn);a.migrate(conn)
    yield conn
    conn.close()

@pytest.mark.parametrize('n,name,parser,count',[(192,'nbs_retail',lambda x:p.nbs(192,x),8),
 (194,'nbs_fai',lambda x:p.nbs(194,x),4),(198,'nbs_property',lambda x:p.nbs(198,x),8),
 (197,'mof_fiscal',p.fiscal,2),(195,'nbs_national',lambda x:p.national(195,x),14),
 (199,'pboc_credit',p.pboc_credit,480),(201,'safe_full',lambda x:p.safe_full(x,'2026-09-29'),3180),
 (205,'nbs_national',lambda x:p.national(205,x),1),(211,'tic',p.tic,8),(212,'bis_ca',lambda x:p.bis_sdmx(x,'CA'),9),
 (213,'sia_sales',p.sia,1),(214,'bb_real',p.bundesbank,10),(215,'eia_crude',p.eia_monthly,1280),(216,'eia_tight',p.steo_tight,213)])
def test_official_documents_parse_and_publish_real_values(local,n,name,parser,count):
    raw=(ROOT/name).read_bytes();rows=parser(raw);assert len(rows)==count
    q=w.publish_records(local,{'number':n,'query':{},'source_ref':'official-real','units':{'values':'verified-source-units'}},rows,{'sha256':'real'})
    assert q['quality']['complete'] and q['quality']['row_count']==count
    code=next((str(rows[0]['data'][key]) for key in ('indCode','indicatorCode','indexCode') if key in rows[0]['data']),None)
    selector=w.profiles.PROFILES[n]['indicator_selector']
    result=cache.read(local,n,{selector:[code]})
    assert result['total']>0 and result['items']


def test_units_and_actual_roles_are_explicit():
    assert p.fiscal((ROOT/'mof_fiscal').read_bytes())[0]['data']['dataVal']==181451
    safe=p.safe_full((ROOT/'safe_full').read_bytes(),'2026-09-29')
    selected=next(x['data'] for x in safe if x['data']['indicatorCode']==110349001 and x['data']['endDate']=='2026-06-30')
    assert selected['dataValue']==pytest.approx(-1572.4668723447)
    assert '亿美元' in selected['indicatorName']
    tight=p.steo_tight((ROOT/'eia_tight').read_bytes())
    assert tight[-1]['data']['dataVal']==pytest.approx(9.471)
    assert tight[-1]['data']['endDate']=='2026-09-30' # later chart cells are zero placeholders
    with pytest.raises(ValueError):p.bis_sdmx((ROOT/'bis_ca').read_bytes(),'SE')
    with pytest.raises(ValueError):p.fiscal((ROOT/'nbs_retail').read_bytes())


def test_etf_role_and_cny_to_ten_thousand_are_verified(local):
    master={'code':'510300','market':'SH','name':'沪深300ETF华泰柏瑞'}
    rows=p.etf_flows(json.loads((ROOT/'em_etf').read_text()),master)
    assert rows[-1]['data']['mainNetInflowAmount']==pytest.approx(-19373.6576)
    q=w.publish_records(local,{'number':209,'source_ref':'EM:510300','units':{'mainNetInflowAmount':'10000CNY'}},rows,{})
    assert q['quality']['row_count']==10
    assert cache.read(local,209,{'fundCode':'510300'})['total']==10
    with pytest.raises(ValueError):p.etf_flows(json.loads((ROOT/'em_etf').read_text()),{**master,'market':'SZ'})


def test_real_pdf_archive_content_and_sparse_vector_retrieval(local,monkeypatch,tmp_path):
    metadata={'announcementId':258473,'guid':'1225660121','title':'投资者关系活动记录表','date':'2026-11-05'}
    result=a.publish(local,metadata,(ROOT/'cninfo_pdf').read_bytes())
    assert result['row_count']>0
    body=a.read(local,169,{'announcementId':258473,'contentLength':100})
    assert len(body['items'][0]['content'])==100
    found=a.read(local,170,{'query':'投资者关系'})
    assert found['total']>0 and found['items'][0]['embeddingStatus']==1
    assert found['items'][0]['blockEnd']>found['items'][0]['blockStart']
    local.execute('DELETE FROM open_announcement_chunk WHERE position=0');local.commit()
    with pytest.raises(LookupError):a.read(local,169,{'announcementId':258473})


def test_expired_latest_archive_does_not_revive_previous_text(local,monkeypatch):
    clock=[1800000000];monkeypatch.setattr(a.time,'time',lambda:clock[0])
    metadata={'announcementId':258473,'guid':'1225660121','title':'投资者关系活动记录表','date':'2026-11-05'}
    a.publish(local,metadata,(ROOT/'cninfo_pdf').read_bytes(),ttl=1000)
    clock[0]+=1;a.publish(local,metadata,(ROOT/'cninfo_pdf').read_bytes(),ttl=2);clock[0]+=3
    with pytest.raises(LookupError):a.read(local,169,{'announcementId':258473})


def test_official_worker_does_not_follow_unreviewed_redirects():
    import httpx
    http=httpx.Client(transport=httpx.MockTransport(lambda request:httpx.Response(302,headers={'location':'https://127.0.0.1/private'})))
    with pytest.raises(ValueError):w.public_get('https://www.eia.gov/public',http)


def test_real_halfyear_review_is_original_chapter_not_generated_summary(local):
    metadata={'announcementId':2225,'guid':'1225475868','title':'贵州茅台2026年半年度报告','date':'2026-08-15',
              'stockCode':'600519','stockName':'贵州茅台','stockSymbol':'600519.SH'}
    a.publish(local,metadata,(ROOT/'annual_pdf').read_bytes())
    result=a.read(local,222,{'stockCode':'600519','pageSize':5})
    row=result['items'][0]
    assert row['reportPeriodEnd']=='2026-06-30' and row['publishDate']=='2026-08-15'
    assert len(row['operationalReview'])==6496 and '管理层讨论与分析' in row['operationalReview']
    with pytest.raises(LookupError):a.read(local,222,{'stockCode':'600519.SZ','pageSize':5})


def test_full_employment_release_has_sixteen_real_indicators(local):
    records=p.employment((ROOT/'mohrss_hubei').read_bytes())
    assert len(records)==16 and {row['data']['endDate'] for row in records}=={'2026-06-30'}
    w.publish_records(local,{'number':205,'source_ref':'湖北人社厅/人社部','units':{'people':'万人','funds':'亿元','rate':'%'}},records,{})
    result=cache.read(local,205,{'indicatorCodes':[],'beginDate':'2026-06-01','endDate':'2026-06-30'})
    assert result['total']==16
    rows={row['indicatorCode']:row for row in result['items']}
    assert rows[110208050]['dataValue']==5.0 and rows[110417605]['dataValue']==41542.6


def test_current_credit_has_blank_future_columns_and_variable_decimal_precision():
    rows=p.pboc_credit((ROOT/'pboc_credit_2026').read_bytes())
    assert len(rows)==360 and max(row['data']['endDt'] for row in rows)=='2026-09-30'
    assert rows[8]['data']['dataVal']==3494460.16
    assert p.nbs(194,(ROOT/'nbs_fai_2026').read_bytes())[-1]['data']['dataVal']==-12.0


def test_announcement_search_detects_deleted_unreturned_postings(local):
    metadata={'announcementId':258473,'guid':'1225660121','title':'投资者关系活动记录表','date':'2026-11-05'}
    a.publish(local,metadata,(ROOT/'cninfo_pdf').read_bytes())
    local.execute('DELETE FROM open_announcement_term');local.commit()
    with pytest.raises(LookupError):a.read(local,170,{'query':'不存在的文字'})


def test_monthly_missing_observation_does_not_claim_continuous_coverage(local):
    # Reuse an actual supported indicator identity, never a synthetic catalogue code.
    rows=p.nbs(192,(ROOT/'nbs_retail').read_bytes())[:1]*2
    rows=[{'key':str(index),'data':{**row['data'],'endDt':day}} for index,(row,day) in enumerate(zip(rows,['2026-06-30','2026-08-31']))]
    w.publish_records(local,{'number':192,'source_ref':'official-gap','units':{'values':'original'}},rows,{})
    code=str(rows[0]['data']['indCode'])
    with pytest.raises(LookupError):cache.read(local,192,{'indCodes':[code],'beginDate':'2026-06-01','endDate':'2026-08-31'})


def test_discovery_failure_never_refreshed_an_older_document(monkeypatch):
    index=b'<a href="/202611/new.html">2026 Official Report</a><a href="/202610/old.html">2026 Official Report</a>'
    visited=[]
    def get(url,client=None):
        visited.append(url)
        return index if url.endswith('/index') else b'not a valid newest release'
    monkeypatch.setattr(w,'public_get',get)
    with pytest.raises(ValueError):w.discover({'number':192,'source':'nbs','discovery_url':'https://www.stats.gov.cn/index','title_keywords':['Official Report'],'url':'https://www.stats.gov.cn/old-fallback','allow_verified_fallback':True})
    assert not any('old' in url for url in visited)


def test_observation_freshness_is_checked_before_any_cache_publication(local):
    rows=p.nbs(192,(ROOT/'nbs_retail').read_bytes())
    with pytest.raises(ValueError):w.publish_records(local,{'number':192,'source_ref':'official-real','units':{'v':'source'},'max_observation_lag_days':1},rows,{})
    assert cache._rows(local,'SELECT COUNT(*) n FROM open_supplementary_batch')[0]['n']==0


def test_more_than_a_thousand_documents_do_not_disable_sparse_search(local,monkeypatch):
    monkeypatch.setattr(a,'extract',lambda raw:'贵州茅台原始公告正文与产品销售数据。')
    for aid in range(1,1002):
        a.publish(local,{'announcementId':aid,'guid':'unit-'+str(aid),'title':'原文检索容量回归','date':'2026-11-05'},b'%PDF-test')
    assert len(a.read(local,170,{'query':'贵州茅台'})['items'])==20


def test_pdf_collection_requires_latest_verified_catalog_before_downloading(local,monkeypatch):
    from core import open_announcement_catalog
    rows=[{'id':258473,'ann_id':'1225660121','title':'投资者关系活动记录表','publish_date':'2026-11-05','url':'finalpage/2026-11-05/1225660121.PDF','code':'600519','name':'贵州茅台','symbol':'600519.SH'}]
    monkeypatch.setattr(w.cache,'_rows',lambda *args,**kwargs:rows)
    monkeypatch.setattr(open_announcement_catalog,'read',lambda *args:[])
    def forbidden(*args,**kwargs):raise AssertionError('Unverified legacy catalog must not cause a PDF download')
    monkeypatch.setattr(w,'public_get',forbidden)
    with pytest.raises(ValueError):w.collect(local,{'number':169,'announcement_id':258473})
