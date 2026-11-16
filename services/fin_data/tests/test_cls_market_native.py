"""Exact native CLS roles, complete website populations and source expiry."""
from contextlib import closing
from datetime import datetime,timezone,timedelta
import importlib.util
from pathlib import Path
import pytest
from core import open_cls_market as c,open_market_products as m
from core.db_connection import get_connection
spec=importlib.util.spec_from_file_location('cls_fixture',Path(__file__).with_name('test_open_market_products.py'));fixture=importlib.util.module_from_spec(spec);spec.loader.exec_module(fixture)
source=fixture.source

class Publisher:
    def get(self,kind,code):
        if kind=='membership':return {'quote':{'secu_code':'sz000001','ori_code':'000001'},'plate':[{'secu_code':'cls80006','secu_name':'教育产业'}]},'0'*64
        if kind=='info':return {'secu_code':'cls80006','secu_name':'教育产业','change':.02,'week_change':-.01,'up_num':1,'down_num':0,'flat_num':0,'limit_up_num':0},'1'*64
        return {'stocks':[{'secu_code':'sz000001','secu_name':'平安银行','last_px':10,'change':.02}]},'2'*64


def test_true_native_cls_identity_and_exact_population_source_snapshots(source):
    c.collect_membership('000001',client=Publisher());c.collect_plate('CLS80006',client=Publisher())
    member=c.memberships(['000001.SZ'])
    assert member['source']=='cls_market_products' and member['conceptSource']=='CLS' and member['completeSubjectSnapshots']
    assert member['items'][0]['conceptCode']=='CLS80006' and member['items'][0]['conceptName']=='教育产业'
    assert c.query(124,dict(conceptType='cls',conceptCode='CLS80006'))['items'][0]['conceptAmount']==1
    body=c.query(130,dict(conceptType='cls',conceptCode='CLS80006',page=1,pageSize=1))
    assert body['total']==1 and body['items'][0]['stockRealQuotes'][0]['currentPrice']==10
    assert 'dataTime' not in body['items'][0] # no exchange clock in publisher response
    assert c.collection_universe()['members'][0]['symbol']=='cls80006'
    with pytest.raises(ValueError):c.query(124,dict(conceptType='jy',conceptCode='CLS80006'))
    with pytest.raises(ValueError):c.query(127,dict(conceptCodes=[]))


def test_genuine_zero_membership_is_attested_but_missing_or_truncated_is_not(source):
    class Empty(Publisher):
        def get(self,kind,code):
            data,digest=super().get(kind,code);data['plate']=[];return data,digest
    c.collect_membership('000001',client=Empty())
    body=c.memberships(['000001']);assert body['total']==0 and body['subjectSnapshots'][0]['rowCount']==0
    class Missing(Publisher):
        def get(self,kind,code):
            data,digest=super().get(kind,code)
            if kind=='membership':data.pop('plate')
            if kind=='stocks':data['stocks']=[]
            return data,digest
    with pytest.raises(ValueError):c.collect_membership('000001',client=Missing())
    with pytest.raises(ValueError,match='denominator'):c.collect_plate('CLS80006',client=Missing())


def test_newer_corrupt_scope_never_revives_old_generation_and_age_never_expires(source):
    _,path=source;c.collect_membership('000001',client=Publisher());new,_=c.collect_membership('000001',client=Publisher())
    with closing(get_connection(db_path=path)) as conn:
        conn.execute('UPDATE open_market_record SET payload_hash=NULL WHERE snapshot_id=%s',(new,));conn.commit()
    with pytest.raises(m.ProductUnavailable):c.memberships(['000001'])
    new,_=c.collect_membership('000001',client=Publisher())
    with closing(get_connection(db_path=path)) as conn:
        for row in conn.execute("SELECT snapshot_id,captured_at FROM open_market_snapshot WHERE dataset='cls_memberships'").fetchall():
            aged=(datetime.fromisoformat(row['captured_at'])-timedelta(days=3)).isoformat()
            conn.execute('UPDATE open_market_snapshot SET captured_at=%s WHERE snapshot_id=%s',(aged,row['snapshot_id']))
        conn.commit()
    assert c.memberships(['000001'])


def test_cls_minute_refresh_updates_one_daily_population_instead_of_append(source):
    _, path = source
    first, _ = c.collect_plate('CLS80006', client=Publisher())

    class Updated(Publisher):
        def get(self, kind, code):
            data, digest = super().get(kind, code)
            if kind == 'stocks':
                data['stocks'][0]['last_px'] = 12
            return data, digest

    second, _ = c.collect_plate('CLS80006', client=Updated())
    assert second == first
    with closing(get_connection(db_path=path)) as conn:
        assert conn.execute("SELECT COUNT(*) AS n FROM open_market_snapshot WHERE dataset='cls_plate'").fetchone()['n'] == 1
        assert conn.execute("SELECT COUNT(*) AS n FROM open_market_record WHERE snapshot_id=%s", (second,)).fetchone()['n'] == 2
    body = c.query(130, dict(conceptType='cls', conceptCode='CLS80006', page=1, pageSize=1))
    assert body['items'][0]['stockRealQuotes'][0]['currentPrice'] == 12
