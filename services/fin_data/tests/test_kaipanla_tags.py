"""Header-aligned real tag samples, scope isolation and false-success regressions."""
from copy import deepcopy
import json
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from core.db_connection import get_connection
from kaipanla.client import Client
from kaipanla.health import monitor
from kaipanla.parsers import SourceError, parse
from kaipanla.registry import DATASETS, request_params, tag_scope
from kaipanla.service import Service, configured_scopes
from kaipanla.store import Store
from tests.test_kaipanla import FakeClient, fixture, seed_tags, NOW


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setattr("kaipanla.service.time.time", lambda: NOW)
    return Store(lambda: get_connection(str(tmp_path / "tags.sqlite")))


@pytest.mark.parametrize("tag_id,count", [("3",17),("7",161),("8",84),("13",487),("16",17),
                                         ("19",213),("20",1309),("21",923),("66",129),("69",387)])
def test_real_tag_pools_use_tszb_without_confusing_sort_codes(tag_id, count):
    body = fixture(f"tag_view_{tag_id}")
    data = parse("tag_stocks", body, "2026-11-02", tag_id=tag_id)
    tag = next(t for t in fixture("robot_tag_config")["List"] if t["TSZB"] == tag_id)
    params = request_params("tag_stocks", tag_scope("801159", tag_id), "2026-11-02", tag=tag)
    assert params["TSZB"] == tag_id and params["TSZB_Type"] == "0"
    assert params["Type"] == "6" and params["IsZZ"] == "0"
    assert data["upstream_total"] == count
    assert len(data["items"]) == min(count,30)
    assert data["field_schema"]
    assert all(len(r["raw_tag_row"]) == len(body["TSZBTitle"]) for r in data["items"])


def test_institution_values_align_to_live_headers_and_period_conflict_is_explicit():
    data = parse("institution_ranking", fixture("filtered_tag_20"), "2026-11-02")
    first = data["items"][0]
    assert first["symbol"] == "601138"
    assert first["metrics"]["increase_ratio"] == 12.48
    assert first["metrics"]["total_holding"] == 32192798662
    assert first["metrics"]["float_share_ratio"] == 2.79
    assert data["institution_context"]["period_status"] == "conflicting_labels"
    assert data["institution_context"]["increase_amount"] is None
    assert data["institution_context"]["report_period"] is None
    assert data["institution_context"]["can_compare_across_periods"] is False
    assert "institution_period_conflict" in data["semantic_warnings"]
    assert next(f for f in data["field_schema"] if f["key"]=="total_holding")["unit"] is None
    assert all(f["base_index"] != 42 for f in data["field_schema"])


def test_base_pe_pb_use_documented_columns_not_unrelated_sort_offsets():
    data = parse("tag_stocks", fixture("tag_view_7"), "2026-11-02", tag_id="7")
    row=data["items"][0]
    assert row["metrics"]["pe_static"] == float(row["raw_row"][62])
    assert row["metrics"]["pe_ttm"] == float(row["raw_row"][61])
    assert next(f for f in data["field_schema"] if f["key"]=="pe_static")["unit"] == "multiple"


def test_missing_values_are_not_zero_and_ambiguous_units_are_not_invented():
    body = fixture("tag_view_20")
    body["TSZBlist"][0][2] = "--"
    body["TSZBlist"][1][2] = "0"
    data = parse("tag_stocks",body,"2026-11-02",tag_id="20")
    assert data["items"][0]["metrics"]["increase_ratio"] is None
    assert data["items"][1]["metrics"]["increase_ratio"] == 0
    assert "extended_units_unverified" in data["semantic_warnings"]


@pytest.mark.parametrize("damage", ["row_count","column_count","header","duplicate","field_identity","nested"])
def test_misaligned_or_changed_tag_fields_are_rejected(damage):
    body = fixture("tag_view_20")
    if damage=="row_count": body["TSZBlist"].pop()
    if damage=="column_count": body["TSZBlist"][0].pop()
    if damage=="header": body["TSZBTitle"][0]="changed"
    if damage=="duplicate": body["TSZBTitle"][3]=body["TSZBTitle"][2]
    if damage=="field_identity": body["TSZBTitle"][2]=body["TSZBTitle"][2].replace("增仓比例","新含义")
    if damage=="nested": body["TSZBlist"][0][2]={"value":"fake"}
    with pytest.raises(SourceError):parse("tag_stocks",body,"2026-11-02",tag_id="20")


def test_open_but_empty_wrong_sort_sample_is_not_accepted():
    with pytest.raises(SourceError,match="上游成功但内容为空"):
        parse("tag_stocks",fixture("tag_8"),"2026-11-02",tag_id="8")


def test_unknown_tag_or_closed_tag_cannot_be_requested(store):
    seed_tags(store)
    client = FakeClient(lambda *_: pytest.fail("must not request restricted tag"))
    service = Service(store,client)
    assert service.refresh("tag_stocks","801159:17","2026-11-02")["status"] == "restricted"
    assert service.read("tag_stocks","801159:17","2026-11-02")["reason_code"] == "tag_restricted"
    with pytest.raises(ValueError):tag_scope("801159","999")
    assert not client.calls


def test_small_tag_pool_replaces_first_page_without_losing_aligned_metrics(store):
    seed_tags(store)
    body=fixture("tag_view_16")
    client=FakeClient(lambda *_:body)
    data=Service(store,client).refresh("tag_stocks","801159:16","2026-11-02")
    assert data["row_count"] == 17 and data["is_complete"] is True
    assert data["query_mode"] == "tag_pool_base_order" and data["ordering"]["TSZB"]=="16"
    assert len(client.calls)==1


def test_two_tags_on_same_plate_and_date_have_separate_snapshots(store):
    seed_tags(store)
    client=FakeClient(lambda _,p:fixture(f"tag_view_{p['TSZB']}"))
    service=Service(store,client)
    for tag in ["16","3"]: service.refresh("tag_stocks",f"801159:{tag}","2026-11-02")
    assert len(service.read("tag_stocks","801159:16","2026-11-02")["field_schema"])==10
    assert len(service.read("tag_stocks","801159:3","2026-11-02")["field_schema"])==2


def test_header_change_between_pages_preserves_last_good_snapshot(store):
    seed_tags(store)
    good=Service(store,FakeClient(lambda *_:fixture("tag_view_16")))
    good.refresh("tag_stocks","801159:16","2026-11-02")
    body=fixture("tag_view_20")
    def answer(_,p):
        data=deepcopy(body)
        if p['Index']!='0':data['TSZBTitle'][0]=data['TSZBTitle'][0].replace('价格','新价格')
        return data
    failed=Service(store,FakeClient(answer)).refresh("tag_stocks","801159:16","2026-11-02")
    assert failed["reason_code"]=="tag_schema_changed" and failed['available'] is False
    assert good.read("tag_stocks","801159:16","2026-11-02")["row_count"]==17


def test_default_collection_and_monitor_include_eight_tag_scopes(store,monkeypatch):
    monkeypatch.delenv("KAIPANLA_TAG_IDS",raising=False)
    scopes=configured_scopes()
    assert len([s for d,s in scopes if d=='tag_stocks'])==8
    report=monitor(store,now=NOW,expected_date='2026-11-02')
    assert report['coverage']['required_scopes']==13
    assert {x['tag_id'] for x in report['datasets'] if x['dataset']=='tag_stocks'}=={'7','8','13','16','19','21','66','69'}
    monkeypatch.setenv('KAIPANLA_TAG_IDS','7,8,7')
    assert len([s for d,s in configured_scopes() if d=='tag_stocks'])==2
    monkeypatch.setenv('KAIPANLA_TAG_IDS','999')
    with pytest.raises(ValueError):configured_scopes()


def test_tag_get_is_cache_only_and_rejects_invalid_ids(store,monkeypatch):
    from kaipanla import routes
    service=Service(store,FakeClient(lambda *_:pytest.fail('GET must not fetch')))
    monkeypatch.setattr(routes,'get_service',lambda:service)
    app=FastAPI();app.include_router(routes.router)
    with TestClient(app) as client:
        path='/api/v1/kaipanla/tag-stocks'
        params={'plate_id':'801159','tag_id':'8','date':'2026-11-02'}
        assert client.get(path,params=params).json()['status']=='not_collected'
        assert client.get(path,params={**params,'tag_id':'99'}).status_code==400
        assert client.get(path,params={**params,'date':'2026-02-31'}).status_code==400


def test_request_budget_and_lease_renewal_are_bounded(store):
    requests=[]
    def answer(request):
        requests.append(request)
        return httpx.Response(200,json=fixture('robot_tag_config'))
    client=Client(transport=httpx.MockTransport(answer),pace=0,max_requests=1)
    params=request_params('tags','801159',None)
    client.fetch('tags',params)
    with pytest.raises(SourceError) as exc:client.fetch('tags',params)
    assert exc.value.code=='request_budget_exceeded' and len(requests)==1
    owner=store.acquire(now=100)
    assert store.renew(owner,now=1000)
    assert store.acquire(now=1601) is None
    assert not store.renew('wrong',now=1602)
    assert not store.renew(owner,now=2501)


def test_cli_collects_explicit_tag_scope_and_reports_empty_configuration(store,monkeypatch):
    from crawl.crawl_kaipanla import collect
    seed_tags(store)
    client=FakeClient(lambda *_:fixture('tag_view_16'))
    service=Service(store,client)
    result,code=collect(service,plate_id='801159',tag_id='16',requested_date='2026-11-02')
    assert code==0 and result['items'][0]['scope']=='801159:16'
    assert len(client.calls)==1 and client.calls[0][1]['TSZB']=='16'
    with pytest.raises(ValueError):collect(service,tag_id='16')
    monkeypatch.setenv('KAIPANLA_TAG_IDS','')
    result,code=collect(service,dataset='tag_stocks',requested_date='2026-11-02')
    assert code==1 and result['status']=='not_configured'


def test_monitor_keeps_semantic_conflicts_separate_from_ingestion_success(store,monkeypatch):
    monkeypatch.setenv('KAIPANLA_TAG_IDS','20')
    seed_tags(store)
    Service(store,FakeClient(lambda *_:fixture('tag_view_20'))).refresh('tag_stocks','801159:20','2026-11-02',max_pages=1)
    report=monitor(store,now=NOW,expected_date='2026-11-02')
    item=next(r for r in report['datasets'] if r['dataset']=='tag_stocks')
    assert item['status']=='partial' and item['reason_code']=='page_budget_exceeded'
    assert item['semantic_status']=='partial' and 'institution_period_conflict' in item['semantic_warnings']


def test_paged_reads_preserve_snapshot_counts_and_support_symbol_lookup(store,monkeypatch):
    from kaipanla import routes
    from app.http_security import install_http_security, FIN_DATA_TOKEN
    seed_tags(store)
    service=Service(store,FakeClient(lambda *_:fixture('tag_view_16')))
    service.refresh('tag_stocks','801159:16','2026-11-02')
    monkeypatch.setattr(routes,'get_service',lambda:service)
    app=FastAPI();app.include_router(routes.router);install_http_security(app)
    path='/api/v1/kaipanla/tag-stocks'
    params={'plate_id':'801159','tag_id':'16','date':'2026-11-02','offset':5,'limit':5}
    with TestClient(app) as client:
        assert client.get(path,params=params).status_code==401
        headers={'X-Fin-Data-Token':FIN_DATA_TOKEN}
        response=client.get(path,params=params,headers=headers).json()
        assert response['row_count']==17 and response['total_matches']==17
        assert response['returned_count']==5 and response['next_offset']==10
        assert 'raw_row' not in response['items'][0]
        symbol=response['items'][0]['symbol']
        one=client.get(path,params={**params,'offset':0,'symbol':symbol,'include_raw':True},headers=headers).json()
        assert one['total_matches']==1 and one['next_offset'] is None
        assert one['items'][0]['symbol']==symbol and 'raw_tag_row' in one['items'][0]
        assert client.get(path,params={**params,'limit':101},headers=headers).status_code==422
        report=client.get('/api/v1/kaipanla/monitor',headers=headers).json()
        page=client.get('/api/v1/kaipanla/monitor',params={'offset':5,'limit':3},headers=headers).json()
        assert page['returned_count']==3 and page['next_offset']==8
        assert page['coverage']==report['coverage'] and page['state_token']==report['state_token']
