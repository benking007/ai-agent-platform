"""Default collection must use the A-share inventory; GETs only inspect caches."""
import json

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.db_connection import get_connection
from kaipanla.service import Service
from kaipanla.store import Store
from tests.test_kaipanla import fixture


def test_default_cli_uses_full_market_and_never_falls_back_to_robot_pool(monkeypatch, capsys):
    import crawl.crawl_kaipanla as cli
    seen = []
    monkeypatch.setattr(cli, "collect_full_market", lambda *a, **k: seen.append(k) or {"status":"pending", "exit_code":0})
    monkeypatch.setattr(cli, "collect", lambda *a, **k: (_ for _ in ()).throw(AssertionError("sample fallback")))
    assert cli.main(["--date", "2026-11-03", "--max-stocks", "80"]) == 0
    assert seen == [{"max_stocks":80}]
    assert json.loads(capsys.readouterr().out)["status"] == "pending"


def test_full_market_cli_with_missing_master_makes_no_upstream_requests(tmp_path, monkeypatch, capsys):
    import crawl.crawl_kaipanla as cli
    class NoNetwork:
        def fetch(self,*a,**k):raise AssertionError("Missing universe must block collection")
    store=Store(lambda:get_connection(str(tmp_path/'missing.sqlite')))
    monkeypatch.setattr(cli, "Service", lambda **k: Service(store,NoNetwork()))
    assert cli.main(["--date", "2026-11-03"]) == 1
    result=json.loads(capsys.readouterr().out)
    assert result["reason_code"] == "stock_master_not_ready" and result["total_tasks"] == 0
    assert result["collection_complete"] is False


def test_direct_stock_and_coverage_gets_preserve_dates_identity_and_not_ready(tmp_path, monkeypatch):
    import kaipanla.routes as routes
    from tests.test_kaipanla import FakeClient
    store=Store(lambda:get_connection(str(tmp_path/'entrypoints.sqlite')))
    bodies={"stock_profile":fixture("stock_profile_600570"),"stock_plates":fixture("stock_plates_600570")}
    service=Service(store,FakeClient(lambda dataset,*_:bodies[dataset]))
    assert service.refresh('stock_profile','600570','2026-11-03')['available']
    assert service.refresh('stock_plates','600570')['available']
    class NoNetwork:
        def fetch(self,*a,**k):raise AssertionError("GET must remain read-only")
    monkeypatch.setattr(routes,'get_service',lambda:Service(store,NoNetwork()))
    app=FastAPI();app.include_router(routes.router)
    with TestClient(app) as client:
        profile=client.get('/api/v1/kaipanla/stock-profile',params={'symbol':'600570','date':'2026-11-03'}).json()
        assert profile['items'][0]['name']=='恒生电子' and profile['data_date']=='2026-11-03'
        assert 'raw_payload' not in profile and 'raw_row' not in profile['items'][0]
        plates=client.get('/api/v1/kaipanla/stock-plates',params={'symbol':'600570','limit':2}).json()
        assert plates['returned_count']==2 and plates['total_matches']==27 and plates['next_offset']==2
        assert plates['data_date'] is None and plates['scope_binding']=='request_evidence'
        analysis=client.get('/api/v1/kaipanla/stock-deep-analysis',params={'symbol':'600570','date':'2026-11-03'}).json()
        assert analysis['stock']['name']=='恒生电子' and analysis['has_evidence'] is True
        assert analysis['ready'] is False and analysis['reason_code']=='analysis_coverage_incomplete'
        coverage=client.get('/api/v1/kaipanla/coverage',params={'date':'2026-11-03'}).json()
        assert coverage['ready'] is False and coverage['coverage']['denominator'] is None
        assert 'stock_master_unavailable' in coverage['reason_codes']
        assert coverage['support_status']['HK']==coverage['support_status']['US']=='not_verified'


def test_stock_related_cached_pools_are_discovered_without_robot_configuration(tmp_path, monkeypatch):
    from kaipanla.analysis import deep_analysis
    from tests.test_kaipanla import FakeClient
    monkeypatch.setenv('KAIPANLA_PLATES','')
    monkeypatch.setenv('KAIPANLA_TAG_IDS','')
    store=Store(lambda:get_connection(str(tmp_path/'discovery.sqlite')))
    service=Service(store,FakeClient(lambda *_:fixture('stock_plates_600570')))
    assert service.refresh('stock_plates','600570')['available']
    # Synthetic rows isolate discovery and temporal matching. They are not live financial observations.
    payload={'data_date':'2026-11-02','row_count':1,'upstream_total':1,'is_complete':True,
             'universe_complete':None,'semantic_status':'partial','semantic_warnings':['synthetic_unknown_unit'],
             'evidence_ids':['synthetic-discovery-contract'],
             'items':[{'symbol':'600570','name':'恒生电子','metrics':{'synthetic_metric':1}}]}
    for scope in ['801170:13','801821:13']:
        store.record('tag_stocks',scope,'2026-11-02',state='healthy',payload=payload)
    report=deep_analysis(store,'600570','2026-11-02')
    growth=next(s for s in report['sections'] if s['key']=='growth')
    assert [e['scope'] for e in growth['evidence']]==['801170:13']
    assert growth['evidence'][0]['data_date']=='2026-11-02'
    assert report['ready'] is False and report['scope_discovery']['certified'] is False
    assert report['scope_discovery']['reason_code']=='historical_plate_membership_unverified'
    today=deep_analysis(store,'600570','2026-11-03')
    assert not any(s['evidence'] for s in today['sections'])


def test_monitor_and_coverage_switch_target_with_full_market_collection_at_16(tmp_path,monkeypatch):
    import kaipanla.routes as routes
    from kaipanla.health import monitor
    store=Store(lambda:get_connection(str(tmp_path/'day-switch.sqlite')))
    monkeypatch.setattr(routes,'get_service',lambda:Service(store))
    # At 17:00 old configured feature pools can retain yesterday's grace window.
    monkeypatch.setattr(routes,'monitor',lambda s,**_:monitor(s,expected_date='2026-11-02'))
    def current_day(s,*,deadline_hour):
        assert deadline_hour==16
        return '2026-11-03'
    monkeypatch.setattr(routes,'calendar_date',current_day)
    app=FastAPI();app.include_router(routes.router)
    with TestClient(app) as client:
        report=client.get('/api/v1/kaipanla/monitor').json()
        assert report['expected_data_date']=='2026-11-03'
        assert report['scoped_expected_data_date']=='2026-11-02'
        assert report['market_coverage']['data_date']=='2026-11-03'
        assert client.get('/api/v1/kaipanla/coverage').json()['data_date']=='2026-11-03'
        assert client.get('/api/v1/kaipanla/monitor',params={'date':'2026-02-31'}).status_code==400
