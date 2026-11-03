"""Research aggregation: real fields, explicit scope, no absent-data conclusions."""
from datetime import datetime

from fastapi import FastAPI
from fastapi.testclient import TestClient
import pytest

from core.db_connection import get_connection
from kaipanla.analysis import deep_analysis
from kaipanla.health import monitor
from kaipanla.parsers import parse
from kaipanla.service import Service, configured_scopes, TZ
from kaipanla.store import Store
from tests.test_kaipanla import fixture, NOW

DAY='2026-11-02'


@pytest.fixture
def store(tmp_path,monkeypatch):
    monkeypatch.setenv('KAIPANLA_PLATES','801159')
    monkeypatch.setenv('KAIPANLA_TAG_IDS','8')
    return Store(lambda:get_connection(str(tmp_path/'analysis.sqlite')))


def seed(store,tag='8',*,complete=False,scope=None):
    data=parse('tag_stocks',fixture(f'tag_view_{tag}'),DAY,tag_id=tag)
    # Completeness is synthetic here to isolate the absence-state contract;
    # real Count/pagination validation has separate fixture tests.
    data.update(dataset='tag_stocks',scope=scope or f'801159:{tag}',is_complete=complete,
                query_mode='tag_pool_base_order',evidence_ids=['real-fixture-reference'])
    store.record('tag_stocks',data['scope'],DAY,state='healthy' if complete else 'partial',payload=data,
                 details={'data_date':DAY,'row_count':data['row_count'],'semantic_status':data['semantic_status'],
                          'semantic_warnings':data['semantic_warnings']},now=NOW)
    return data


def test_deep_analysis_exposes_research_dimensions_and_real_tag_evidence(store):
    data=seed(store)
    symbol=data['items'][0]['symbol']
    report=deep_analysis(store,symbol,DAY,now=NOW)
    assert report['analysis_name']=='个股深度分析' and report['available'] is False
    assert report['ready'] is False and report['has_evidence'] is True
    assert report['stock']['symbol']==symbol and report['stock']['market']=='CN'
    assert len(report['sections'])==10 and report['coverage']['full_market'] is False
    income=next(s for s in report['sections'] if s['key']=='income')
    assert income['status']=='observed'
    evidence=income['evidence'][0]
    assert evidence['metrics']['dividend_yield']==data['items'][0]['metrics']['dividend_yield']
    assert evidence['data_date']==DAY and evidence['tag_name']=='高股息'
    assert 'raw_row' not in evidence and 'raw_tag_row' not in evidence
    assert report['status']=='not_ready' and report['reason_code']=='analysis_coverage_incomplete'
    assert report['completeness']['status']=='incomplete'


def test_partial_or_missing_data_does_not_mean_stock_has_no_feature(store):
    seed(store)
    report=deep_analysis(store,'999999',DAY,section='income',now=NOW)
    assert report['available'] is False and report['stock']['name'] is None
    assert report['status']=='not_ready'
    assert report['sections'][0]['status']=='unknown'
    assert 'absence_not_global_evidence' in report['warnings']
    assert report['sections'][0]['coverage']['incomplete_scopes']


def test_complete_scoped_absence_is_explicitly_limited_to_checked_pools(store):
    seed(store,complete=True)
    report=deep_analysis(store,'999999',DAY,section='income',now=NOW)
    assert report['sections'][0]['status']=='not_observed_in_checked_scopes'
    assert report['coverage']['full_market'] is False
    assert 'absence_not_global_evidence' in report['warnings']


def test_failed_latest_attempt_preserves_evidence_with_warning(store):
    data=seed(store,complete=True)
    store.record('tag_stocks','801159:8',DAY,state='failed',reason_code='network_error',now=NOW+1)
    report=deep_analysis(store,data['items'][0]['symbol'],DAY,section='income',now=NOW+2)
    assert report['available'] is False and report['has_evidence'] is True and report['status']=='not_ready'
    assert 'last_attempt_failed_using_snapshot' in report['warnings']


def test_cross_date_cache_is_rejected_instead_of_relabelled(store):
    data=seed(store,complete=True)
    data['data_date']='2026-11-03'
    store.record('tag_stocks','801159:8',DAY,state='healthy',payload=data,now=NOW)
    report=deep_analysis(store,data['items'][0]['symbol'],DAY,section='income',now=NOW)
    assert report['available'] is False and report['coverage']['available_scopes']==0
    assert 'snapshot_date_mismatch' in report['warnings']


def test_date_default_uses_verified_calendar_and_explicit_date_works_without_calendar(store):
    data=seed(store)
    symbol=data['items'][0]['symbol']
    missing=deep_analysis(store,symbol,now=NOW)
    assert missing['reason_code']=='calendar_unavailable'
    conn=store.connect()
    try:
        conn.execute('CREATE TABLE core_trade_calendar (trade_date TEXT,market TEXT,is_trade_day INTEGER)')
        conn.executemany('INSERT INTO core_trade_calendar VALUES (?,?,?)',[(DAY,'SH',1),('2026-11-03','SH',1)])
        conn.commit()
    finally:conn.close()
    before=deep_analysis(store,symbol,section='income',now=NOW)
    assert before['data_date']==DAY and before['available'] is False and before['has_evidence'] is True
    after=deep_analysis(store,symbol,section='income',now=datetime(2026,11,3,20,tzinfo=TZ).timestamp())
    assert after['data_date']=='2026-11-03' and after['available'] is False


def test_institution_period_conflicts_remain_attached_to_deep_analysis(store,monkeypatch):
    monkeypatch.setenv('KAIPANLA_TAG_IDS','20')
    data=seed(store,'20')
    report=deep_analysis(store,data['items'][0]['symbol'],DAY,section='institution',now=NOW)
    evidence=report['sections'][0]['evidence'][0]
    assert evidence['institution_context']['report_period'] is None
    assert evidence['institution_context']['can_compare_across_periods'] is False
    assert 'institution_period_conflict' in evidence['warnings']


def test_unconfigured_plate_and_closed_tags_do_not_trigger_fallback_requests(store,monkeypatch):
    seed(store)
    monkeypatch.setenv('KAIPANLA_TAG_IDS','9,17')
    report=deep_analysis(store,'600519',DAY,plate_id='801821',now=NOW)
    assert report['available'] is False
    assert all(section['status']=='unknown' for section in report['sections'])


def test_unmatched_pool_semantic_warnings_remain_in_coverage_diagnostics(store,monkeypatch):
    monkeypatch.setenv('KAIPANLA_TAG_IDS','20')
    seed(store,'20',complete=True)
    report=deep_analysis(store,'600570',DAY,section='institution',now=NOW)
    assert 'institution_period_conflict' not in report['warnings']
    section=report['sections'][0]
    assert 'institution_period_conflict' not in section['warnings']
    assert any('institution_period_conflict' in item['semantic_warnings']
               for item in section['coverage']['diagnostics'])
    assert section['evidence']==[] and report['available'] is False


def verified_contract_store(monkeypatch,*,break_scope=None,change=None,omit=None,name='测试股票'):
    """Synthetic future coverage assertions, not proof of upstream support.

    This positive fixture checks that the gate can open only after a collector
    supplies independently verified complete-universe and field contracts.
    """
    from kaipanla.registry import TAG_NAMES
    monkeypatch.setenv('KAIPANLA_TAG_IDS',','.join(TAG_NAMES))
    class ContractStore:
        def stock_observations(self,scopes,symbol,requested_date):
            entries=[]
            for dataset,scope in scopes:
                if (dataset,scope)==omit:
                    entries.append({'dataset':dataset,'scope':scope,'available':False,
                                    'last_attempt_status':'not_collected','reason_code':'never_collected'})
                    continue
                metadata={'data_date':DAY,'row_count':1,'upstream_total':1,'is_complete':True,
                          'universe_complete':True,'semantic_status':'verified','semantic_warnings':[],
                          'evidence_ids':['synthetic-contract-evidence']}
                row={'symbol':symbol,'name':name,'metrics':{'test_metric':1}}
                if dataset=='auction':
                    row.update(price=21.15,time_label='09:25')
                entry={'dataset':dataset,'scope':scope,'available':True,'metadata':metadata,
                       'items':[row],'fetched_at':NOW,'last_attempt_status':'healthy','reason_code':None}
                if (dataset,scope)==break_scope:
                    change(entry)
                entries.append(entry)
            return entries
    return ContractStore()


def test_complete_verified_contract_can_be_ready_without_filter_bypass(monkeypatch):
    store=verified_contract_store(monkeypatch)
    all_sections=deep_analysis(store,'600570',DAY,now=NOW)
    assert all_sections['available'] is True and all_sections['ready'] is True
    assert all_sections['completeness']['status']=='complete'
    assert len(all_sections['completeness']['complete_sections'])==10
    selected=deep_analysis(store,'600570',DAY,section='auction',now=NOW)
    assert selected['ready'] is True and len(selected['sections'])==1
    assert selected['completeness']==all_sections['completeness']


@pytest.mark.parametrize('name',[None,'','   '])
def test_complete_source_coverage_without_verified_stock_identity_is_not_ready(monkeypatch,name):
    store=verified_contract_store(monkeypatch,name=name)
    report=deep_analysis(store,'999999',DAY,section='auction',now=NOW)
    assert report['has_evidence'] is True and report['available'] is False
    assert report['stock']['name'] is None
    assert any('stock_identity_unverified' in item['reason_codes'] for item in report['completeness']['missing_reasons'])


def test_conflicting_stock_names_block_ready_even_with_complete_source_coverage(monkeypatch):
    store=verified_contract_store(monkeypatch,break_scope=('auction','600570'),
                                  change=lambda entry:entry['items'][0].update(name='另一只股票'))
    report=deep_analysis(store,'600570',DAY,section='auction',now=NOW)
    assert report['available'] is False and report['stock']['name'] is None
    assert any('stock_name_conflict' in item['reason_codes'] for item in report['completeness']['missing_reasons'])


@pytest.mark.parametrize('field,value,reason',[
    ('universe_complete',None,'universe_coverage_unverified'),
    ('is_complete',False,'pagination_completeness_unverified'),
    ('row_count',2,'pagination_count_unverified'),
    ('semantic_status','partial','field_contract_unverified'),
    ('semantic_warnings',['unit_unverified'],'field_contract_unverified'),
    ('evidence_ids',[],'coverage_evidence_missing'),
    ('data_date','2026-11-03','snapshot_date_mismatch'),
])
def test_single_unverified_required_feature_blocks_entire_report_even_when_filtered(monkeypatch,field,value,reason):
    store=verified_contract_store(monkeypatch,break_scope=('tag_stocks','801159:8'),
                                  change=lambda entry:entry['metadata'].update({field:value}))
    report=deep_analysis(store,'600570',DAY,section='auction',plate_id='801821',now=NOW)
    assert report['has_evidence'] is True and report['available'] is False and report['ready'] is False
    assert report['status']=='not_ready' and report['reason_code']=='analysis_coverage_incomplete'
    assert report['completeness']['missing_sections']==['income']
    assert any(reason in item['reason_codes'] for item in report['completeness']['missing_reasons'])


def test_auction_hit_cannot_make_missing_research_data_available(monkeypatch):
    store=verified_contract_store(monkeypatch,omit=('tag_stocks','801159:8'))
    report=deep_analysis(store,'600570',DAY,section='auction',now=NOW)
    assert report['has_evidence'] is True and report['sections'][0]['status']=='observed'
    assert report['ready'] is False and report['available'] is False
    assert report['completeness']['missing_sections']==['income']


def test_latest_failed_or_expired_snapshot_cannot_be_ready(monkeypatch):
    for change,reason in [(lambda entry:entry.update(last_attempt_status='failed'),'latest_collection_not_healthy'),
                          (lambda entry:entry.update(fetched_at=NOW-86401),'cache_expired')]:
        store=verified_contract_store(monkeypatch,break_scope=('tag_stocks','801159:8'),change=change)
        report=deep_analysis(store,'600570',DAY,now=NOW)
        assert report['available'] is False and report['has_evidence'] is True
        assert any(reason in item['reason_codes'] for item in report['completeness']['missing_reasons'])


def test_complete_universe_non_membership_is_not_reported_as_not_applicable(monkeypatch):
    store=verified_contract_store(monkeypatch,break_scope=('tag_stocks','801159:8'),
                                  change=lambda entry:entry.update(items=[]))
    report=deep_analysis(store,'600570',DAY,now=NOW)
    income=next(item for item in report['sections'] if item['key']=='income')
    assert report['ready'] is True
    assert income['status']=='not_observed_in_verified_universe'
    assert income['status']!='not_applicable' and income['evidence']==[]


def test_api_is_cache_only_and_validates_names_filters_and_pagination(store,monkeypatch):
    import kaipanla.routes as routes
    class NoNetwork:
        def fetch(self,*args,**kwargs):pytest.fail('Deep analysis must not fetch upstream')
    data=seed(store)
    monkeypatch.setattr(routes,'get_service',lambda:Service(store,NoNetwork()))
    app=FastAPI();app.include_router(routes.router)
    params={'symbol':data['items'][0]['symbol'],'date':DAY}
    path='/api/v1/kaipanla/stock-deep-analysis'
    with TestClient(app) as client:
        response=client.get(path,params={**params,'limit':2})
        assert response.status_code==200  # Business readiness is explicit, not a transient network error.
        first=response.json()
        assert first['ready'] is False and first['reason_code']=='analysis_coverage_incomplete'
        assert first['returned_count']==2 and first['next_offset']==2 and first['total_matches']==10
        second=client.get(path,params={**params,'limit':2,'offset':2}).json()
        assert second['coverage']==first['coverage']
        assert client.get(path,params={**params,'section':'income'}).json()['total_matches']==1
        assert client.get(path,params={**params,'section':'made_up'}).status_code==400
        assert client.get(path,params={**params,'date':'2026-02-31'}).status_code==400
        assert client.get(path,params={**params,'symbol':'00700.HK'}).status_code==422


def test_monitor_paging_preserves_global_analysis_coverage_alert(store,monkeypatch):
    import kaipanla.routes as routes
    class NoNetwork:
        def fetch(self,*args,**kwargs):pytest.fail('Monitor must not fetch upstream')
    monkeypatch.setattr(routes,'get_service',lambda:Service(store,NoNetwork()))
    app=FastAPI();app.include_router(routes.router)
    with TestClient(app) as client:
        for offset in (0,1,3):
            result=client.get('/api/v1/kaipanla/monitor',params={'limit':1,'offset':offset}).json()
            assert result['ready'] is False
            assert any(a['code']=='analysis_coverage_incomplete' for a in result['alerts'])


def test_health_separates_collection_semantics_and_analysis_readiness(store,monkeypatch):
    monkeypatch.setenv('KAIPANLA_TAG_IDS','')
    # Synthetic ingestion states exercise health, not upstream parser semantics.
    for dataset,scope in configured_scopes():
        payload={'data_date':None if dataset=='tags' else DAY,'row_count':1,'items':[]}
        details={'data_date':payload['data_date'],'row_count':1}
        if dataset=='institution_ranking':
            payload.update(semantic_status='partial',semantic_warnings=['institution_period_conflict'])
            details.update(semantic_status='partial',semantic_warnings=['institution_period_conflict'])
        store.record(dataset,scope,None if dataset=='tags' else DAY,state='healthy',payload=payload,details=details,now=NOW)
    first=monitor(store,now=NOW,expected_date=DAY)
    assert first['ready'] is False and first['health']['collection']['ready'] is True
    assert first['health']['semantics']['status']=='partial'
    assert first['health']['analysis']['ready'] is False
    alerts=[a for a in first['alerts'] if a['code']=='semantic_contract_incomplete']
    assert len(alerts)==1 and alerts[0]['action']=='review_field_contract'
    later=monitor(store,now=NOW+60,expected_date=DAY)
    assert later['state_token']==first['state_token'] and later['alerts']==first['alerts']
    store.record('institution_ranking','801159',DAY,state='failed',reason_code='network_error',now=NOW+1)
    failed=monitor(store,now=NOW+2,expected_date=DAY)
    item=next(x for x in failed['datasets'] if x['dataset']=='institution_ranking')
    assert item['semantic_basis']=='last_good_snapshot'
    assert 'institution_period_conflict' in item['semantic_warnings']
