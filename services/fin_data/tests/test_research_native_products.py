"""Real publisher reports, PDF fiscal-year verification and persistent snapshots."""
from pathlib import Path
import json
import pytest
from core.db_connection import get_connection
from open_products import research_native as n,research_archive as a
R=Path(__file__).parent/'fixtures/remaining_public'
MASTER={'id':3511,'code':'600519','symbol':'600519.SH','name':'贵州茅台','market':'SH'}

@pytest.fixture
def local(tmp_path):
 c=get_connection(db_path=str(tmp_path/'research.sqlite'));n.migrate(c);a.migrate(c)
 raw=json.loads((R/'research_em').read_text());reports=[n.normalize(row,MASTER,raw['currentYear']) for row in raw['data']]
 news=[dict(date=row['create_time'],newsId=str(row['id']),title=row['title'],summary=row['summary'],entityCode='600519',entityName='贵州茅台',relevance=5) for row in json.loads((R/'entity_news.json').read_text())]
 n.publish(c,MASTER,reports,news,'2020-01-01','2026-11-06',evidence=raw)
 yield c,raw
 c.close()


def test_response_current_year_never_anchors_a_january_forecast(local):
 c,raw=local
 rows=n.read(c,166,{'stockCode':'600519'})['items']
 assert len(rows)==54 and all('epsForecastT1' not in row and 'tYear' not in row for row in rows)
 assert next(row for row in rows if row['guid']=='AP202611041831416424')['ratingDescription']=='优于大市' # EM standardized rating is 增持
 text=a.extract((R/'research_pdf').read_bytes())
 assert n.attach_forecasts(c,'600519','AP202611041831416424',text)
 rows=n.read(c,166,{'stockCode':'600519'})['items'];row=next(row for row in rows if row['guid']=='AP202611041831416424')
 assert row['tYear']=='2025' and row['epsForecastT1']==64.62 and row['epsForecastT2']==70.01 and row['epsForecastT3']==73.98
 assert row['peForwardT1']==22.9
 assert not n.attach_forecasts(c,'600519','AP202601051815430375',text) # same publication year, different actual forecast


def test_actual_entity_news_tone_and_same_institution_changes(local):
 c,_=local
 assert n.read(c,161,{'stockCode':'600519'})['total']==3
 assert n.read(c,164,{'stockCode':'600519'})['total']>30
 changed=n.read(c,167,{'stockCode':'600519'})
 assert changed['total']>20 and all(row['investRatingChg'] in [1,2,3] for row in changed['items'])
 assert all('tPlus1YProfitForecastChg' not in row for row in changed['items'])
 with pytest.raises(LookupError):n.read(c,166,{'stockCode':'600519.SZ'})
 with pytest.raises(ValueError):n.read(c,164,{'stockCode':'600519','beginTime':'2026-01-01 12:00:00'})


def test_latest_short_ttl_research_is_served_past_ttl(local,monkeypatch):
 c,_=local;old,body=n.snapshot(c,'600519');clock=[1800000000];monkeypatch.setattr(n.time,'time',lambda:clock[0])
 n.publish(c,MASTER,body['reports'],body['news'],'2020-01-01','2026-11-06',evidence={},ttl=100)
 clock[0]+=1;n.publish(c,MASTER,body['reports'],body['news'],'2020-01-01','2026-11-06',evidence={},ttl=1)
 clock[0]+=2
 latest,_=n.snapshot(c,'600519')
 assert latest['version_id']!=old['version_id'] and latest['valid_until']<clock[0]


def test_real_report_sparse_index_and_resume_after_partial_backfill(local):
 c,_=local;guid='AP202611041831416424'
 a.publish(c,dict(reportId=guid,guid=guid,title='贵州茅台盈利预测',date='2026-11-04'),(R/'research_pdf').read_bytes())
 results=a.read(c,170,{'query':'贵州茅台盈利预测'})
 assert results['items'] and results['items'][0]['reportId']==guid
 c.execute('DELETE FROM open_report_text_manifest');c.commit()
 with pytest.raises(LookupError):a.read(c,170,{'query':'不在文中的词'})
 first=a.backfill(c,limit=1);assert first['processed']==1
 assert a.backfill(c,after=first['next_cursor'],limit=1)['complete']
 assert a.read(c,170,{'query':'贵州茅台盈利预测'})['items']
