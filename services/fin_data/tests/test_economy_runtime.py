"""Immutable official economy snapshots reject stale, unknown and corrupt inputs."""
import json
from datetime import datetime,timezone,timedelta
import pytest
from core.db_connection import get_connection
from core import open_market_products as m
from open_products import economy_runtime as e


def test_curve_derivation_preserves_maturity_and_expiry(tmp_path,monkeypatch):
    path=str(tmp_path/'db');conn=get_connection(db_path=path);m.initialize(conn)
    monkeypatch.setattr(m,'get_connection',lambda:get_connection(db_path=path))
    e.publish(conn,'yield-curve','2026-11-05','2026-11-05',[
        {'tradeDate':'2026-11-05','curveCode':'CNYYC','curveName':'中债国债到期收益率曲线','yield3m':1.01,'yield3y':1.4,'yield10y':1.8}])
    result=e.read(conn,'government','2026-11-05','2026-11-05',[])
    assert result==[{'date':'2026-11-05','bnd3m':1.01,'bnd10y':1.8}]
    assert 'bnd2y' not in result[0]
    old=(datetime.now(timezone.utc)-timedelta(days=8)).isoformat()
    conn.execute('UPDATE open_market_snapshot SET captured_at=%s',(old,));conn.commit()
    with pytest.raises(LookupError,match='expired'):e.read(conn,'government','2026-11-05','2026-11-05',[])
    conn.close()


def test_native_indicator_scope_and_integrity(tmp_path,monkeypatch):
    path=str(tmp_path/'db');conn=get_connection(db_path=path);m.initialize(conn)
    monkeypatch.setattr(m,'get_connection',lambda:get_connection(db_path=path))
    row={'indicatorCode':601280001,'indicatorName':'SHIBOR:隔夜','endDate':'2026-11-05','dataValue':1.5}
    e.publish(conn,'shibor','2026-11-05','2026-11-05',[row])
    assert e.read(conn,'shibor','2026-11-05','2026-11-05',['601280001'])==[row]
    with pytest.raises(LookupError,match='unsupported'):e.read(conn,'shibor','2026-11-05','2026-11-05',['unknown'])
    conn.execute('UPDATE open_market_record SET payload=%s',(json.dumps({**row,'dataValue':99}),));conn.commit()
    with pytest.raises(m.ProductUnavailable):e.read(conn,'shibor','2026-11-05','2026-11-05',[])
    conn.close()


def test_official_curves_prove_response_date_identity_and_every_standard_value():
    from pathlib import Path
    fixtures=Path(__file__).parent/'fixtures'/'economy_public'
    for kind,count in [('gov',17),('cdb',21),('mtn_aaplus',9)]:
        raw=(fixtures/('chinabond_'+kind+'_json.json')).read_bytes()
        book=(fixtures/('chinabond_'+kind+'.xlsx')).read_bytes()
        points=e.verified_china_curve(kind,'2026-11-05',raw,book)
        assert len(points)==count
        assert 1 in points
        dated=json.loads(raw)
        for key,value,message in [('worktime','2026-11-04','date_unverified'),('ycDefId','wrong','identity_mismatch'),('ycDefName','wrong','identity_mismatch')]:
            changed=[{**dated[0],key:value}]
            with pytest.raises(ValueError,match=message):e.verified_china_curve(kind,'2026-11-05',json.dumps(changed).encode(),book)
        changed=json.loads(raw);changed[0]['seriesData']=[p for p in changed[0]['seriesData'] if p[0]!=1]
        with pytest.raises(ValueError,match='mismatch'):e.verified_china_curve(kind,'2026-11-05',json.dumps(changed).encode(),book)
        changed=json.loads(raw)
        for point in changed[0]['seriesData']:
            if point[0]==1:point[1]+=1
        with pytest.raises(ValueError,match='mismatch'):e.verified_china_curve(kind,'2026-11-05',json.dumps(changed).encode(),book)
    with pytest.raises(ValueError,match='workbook_curve_identity'):
        e.verified_china_curve('gov','2026-11-05',(fixtures/'chinabond_gov_json.json').read_bytes(),(fixtures/'chinabond_cdb.xlsx').read_bytes())


def test_unchecked_old_curve_rejected_and_source_watermarks_are_actual(tmp_path,monkeypatch):
    path=str(tmp_path/'db');conn=get_connection(db_path=path);m.initialize(conn)
    monkeypatch.setattr(m,'get_connection',lambda:get_connection(db_path=path))
    m.save_snapshot('eco_government','*','2026-11-05','2026-11-05',[{'date':'2026-11-05','bnd10y':1.8}],provider='official',conn=conn)
    with pytest.raises(LookupError,match='requires_recollection'):e.read(conn,'government','2026-11-05','2026-11-05',[])
    result=e.publish(conn,'shibor','2026-11-01','2026-11-06',[{'endDate':'2026-11-05','indicatorCode':601280001,'dataValue':1.5}])
    assert result['coverage_start']==result['coverage_end']=='2026-11-05'
    assert result['observation_watermarks']=={'601280001':'2026-11-05'}
    with pytest.raises(LookupError,match='watermark_stale'):
        e.publish(conn,'shibor','2026-09-01','2026-11-06',[{'endDate':'2026-09-01','indicatorCode':601280001,'dataValue':1.5}])
    with pytest.raises(LookupError,match='watermark_stale'):
        e.observation_bounds('fred',[{'endDate':'2026-08-31','indicatorCode':150011060},{'endDate':'2026-11-05','indicatorCode':150011061},{'endDate':'2026-11-05','indicatorCode':150011062}],'2026-08-01','2026-12-01')
    assert e.observation_bounds('money',[{'month':'202609'}],'2026-01-01','2026-11-06')[:2]==('2026-09-30','2026-09-30')
    with pytest.raises(LookupError,match='watermark_stale'):e.observation_bounds('money',[{'month':'202606'}],'2026-01-01','2026-11-06')
    conn.close()
