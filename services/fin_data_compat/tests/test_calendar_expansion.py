"""Holiday-aware reference examples, complete coverage and authenticated HTTP calls."""
from copy import deepcopy
from datetime import date, timedelta
import json
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
import pytest

from compat import calendar_expansion as cal
from compat.config import Settings
from compat.errors import APIError
from compat.main import create_app
from compat.mapping import map_page, source_params
from compat.registry import OPERATIONS


def operation(mapper):
    return next(op for op in OPERATIONS if op.mapper == mapper)


def snapshot(op, request):
    query = source_params(op, request)
    start, end = date.fromisoformat(query['start_date']), date.fromisoformat(query['end_date'])
    # Isolated fixture, not a trading-calendar fallback in production.
    closed = ({date(2025, 5, n) for n in range(1, 6)}
              | {date(year,1,1) for year in range(2021,2027)}
              | {date(2025,4,4), date(2023,9,29)})
    days = [start+timedelta(days=n) for n in range((end-start).days+1)]
    rows = [dict(market='SH',trade_date=d.isoformat(),is_trade_day=int(d.weekday()<5 and d not in closed)) for d in days]
    return dict(items=rows,total=len(rows),page=1,page_size=1500,source='core_trade_calendar')


def test_derived_object_matches_reference_holiday_and_month_roll_examples():
    op=operation('calendar_derived')
    request=cal.DerivedRequest(tradeDate='2025-05-19')
    result=map_page(op,request,snapshot(op,request))
    data=result['data']
    assert data['pubDate']=='2025-05-19 00:00:00'
    assert data['before1Day']=='2025-05-16 00:00:00'
    assert data['before2Week']=='2025-04-30 00:00:00'
    assert data['before1Month']=='2025-04-18 00:00:00'
    assert data['before1Year']=='2024-05-17 00:00:00'
    assert data['firstCtMonth']=='2025-05-06 00:00:00'
    assert data['lastCtMonth']=='2025-05-30 00:00:00'
    assert data['after3Day']=='2025-05-22 00:00:00'
    assert set(data)==set(cal.DerivedDates.model_fields)
    op.response.model_validate(result)


@pytest.mark.parametrize('base,expected',[
    ('2025-05-06',{'pubDate':'2025-05-06','before1Week':'2025-04-24','before2Week':'2025-04-17','before1Month':'2025-04-03'}),
    ('2025-05-18',{'pubDate':'2025-05-16','before1Day':'2025-05-15','before1Week':'2025-05-09','firstCtWeek':'2025-05-12'}),
    ('2024-03-31',{'pubDate':'2024-03-29','before1Month':'2024-02-29','after1Day':'2024-04-01'}),
])
def test_live_reference_confirmed_holiday_weekend_and_leap_month_rules(base,expected):
    # Independently called Investoday samples, 2026-11-05; calendar input remains
    # isolated fixture data. This checks calculation conventions, not source completeness.
    op=operation('calendar_derived'); request=cal.DerivedRequest(tradeDate=base)
    actual=map_page(op,request,snapshot(op,request))['data']
    assert {key:actual[key][:10] for key in expected}==expected


def test_all_23_derived_fields_match_four_independent_live_reference_samples():
    fixture=json.loads((Path(__file__).parent/'fixtures/investoday_observations_20261105.json').read_text())
    op=operation('calendar_derived')
    for sample in fixture['calendars']:
        request=cal.DerivedRequest(**sample['parameters'])
        assert map_page(op,request,snapshot(op,request))['data']==sample['data']


def test_live_m6_cycle_rolls_the_holiday_boundary_back_and_includes_both_ends(monkeypatch):
    fixture=json.loads((Path(__file__).parent/'fixtures/investoday_observations_20261105.json').read_text())['cycle']
    monkeypatch.setattr(cal,'today',lambda:date.fromisoformat(fixture['as_of']))
    op=operation('calendar_cycle'); request=cal.CycleRequest(**fixture['parameters'])
    body=snapshot(op,request); live_dates=set(fixture['dates']); first=min(live_dates)
    # The live list supplies the compared interval's calendar; the earlier
    # padding is isolated input. This verifies cycle selection, not source data.
    for row in body['items']:
        if row['trade_date']>=first:
            row['is_trade_day']=int(row['trade_date'] in live_dates)
    result=map_page(op,request,body)
    assert result['data']==fixture['dates']
    assert result['data'][0]=='2026-04-30'
    assert len(result['data'])==126


def test_cycle_keeps_month_end_leap_day_and_one_request_clock(monkeypatch):
    monkeypatch.setattr(cal,'today',lambda:date(2024,3,31))
    request=cal.CycleRequest(cycle='M1')
    op=operation('calendar_cycle')
    assert source_params(op,request)['start_date']=='2024-01-29'
    body=snapshot(op,request)
    # Date switches while upstream HTTP is in flight; the request keeps its anchor.
    monkeypatch.setattr(cal,'today',lambda:date(2024,4,1))
    result=map_page(op,request,body)
    assert result['data'][0]=='2024-02-29'
    assert result['data'][-1]=='2024-03-29'
    assert all(date.fromisoformat(d).weekday()<5 for d in result['data'])


@pytest.mark.parametrize('fault',['missing_closed_day','duplicate','wrong_market','bad_flag','float_flag','false_total'])
def test_incomplete_or_malformed_calendar_is_not_fabricated(fault):
    op=operation('calendar_derived'); request=cal.DerivedRequest(tradeDate='2025-05-19')
    body=snapshot(op,request)
    if fault=='missing_closed_day':
        body['items']=[row for row in body['items'] if row['trade_date']!='2025-05-01']
        body['total']=len(body['items'])
    elif fault=='duplicate':
        body['items'][-1]=deepcopy(body['items'][0])
    elif fault=='wrong_market': body['items'][0]['market']='SZ'
    elif fault=='bad_flag': body['items'][0]['is_trade_day']='open'
    elif fault=='float_flag': body['items'][0]['is_trade_day']=1.0
    elif fault=='false_total': body['total']+=1
    with pytest.raises(APIError) as error:
        map_page(op,request,body)
    assert error.value.code==(50301 if fault=='missing_closed_day' else 50302)


def test_http_reference_shapes_key_validation_and_failed_quota_release(tmp_path,monkeypatch):
    monkeypatch.setattr(cal,'today',lambda:date(2025,5,19))
    missing=False
    def upstream(request):
        nonlocal missing
        assert request.url.path=='/api/open-data/v1/calendar/window'
        assert request.headers['X-Fin-Data-Token']=='internal'
        op=operation('calendar_cycle' if request.url.params['start_date']=='2025-03-19' else 'calendar_derived')
        payload=cal.CycleRequest(cycle='M1') if op.mapper=='calendar_cycle' else cal.DerivedRequest(tradeDate='2025-05-19')
        body=snapshot(op,payload)
        if missing:
            body['items'].pop(); body['total']-=1
        return httpx.Response(200,json=body)
    app=create_app(Settings(database=str(tmp_path/'gateway.db'),findata_token='internal'),
                   http_client=httpx.AsyncClient(transport=httpx.MockTransport(upstream)))
    with TestClient(app) as client:
        token=app.state.store.create_session({'issuer':'https://test.invalid','sub':'calendar'})
        principal=app.state.store.session(token)['user']['id']
        key=app.state.store.create_key(principal,'calendar')['api_key']
        headers={'apiKey':key}
        path='/api/compat/v1/trade-calender/special-date'
        assert client.get(path).status_code==401
        response=client.get(path,params={'tradeDate':'2025-05-19'},headers=headers)
        assert response.status_code==200,response.text
        assert isinstance(response.json()['data'],dict)
        response=client.get(path+'/cn/list',params={'cycle':'M1'},headers=headers)
        assert response.status_code==200,response.text
        assert response.json()['data'][0]=='2025-04-18'
        assert client.get(path+'/cn/list',headers=headers).status_code==400
        assert client.get(path,params={'tradeDate':'0001-01-01'},headers=headers).status_code==400
        missing=True
        assert client.get(path,params={'tradeDate':'2025-05-19'},headers=headers).json()['code']==50301
        assert app.state.store.usage(principal)['used']==2
        assert app.state.store.usage(principal)['reserved']==0
