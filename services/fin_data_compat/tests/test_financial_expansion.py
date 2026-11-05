"""Financial reference fields preserve distinct profits, equity and report periods."""
from copy import deepcopy

import httpx
from fastapi.testclient import TestClient
import pytest

from compat.config import Settings
from compat.main import create_app


@pytest.fixture
def gateway(tmp_path):
    override={}
    def respond(request):
        assert request.url.path=='/api/open-data/v1/stock/financial-statements'
        assert request.headers['X-Fin-Data-Token']=='source'
        assert 'apikey' not in request.headers
        kind=request.url.params['statement_type']
        row=dict(ts_code='600519.SH',stock_name='茅台',end_date='2024-12-31',publish_date='2025-04-28',report_type='4',
                 n_income=90,n_income_attr_p=60,basic_eps=2.5,total_assets=1200,total_liab=300,
                 total_hldr_eqy_inc_min_int=900,total_hldr_eqy_exc_min_int=800,total_share=250,
                 n_cashflow_act=0,n_cashflow_inv_act=-20,n_cash_flows_fnc_act=5,private='secret')
        body=dict(items=[row],total=1,page=1,page_size=100,source='financial_statements',statement_type=kind,
                  units=dict(amount='CNY',eps='CNY_per_share'),date_filter='report_period_end',
                  value_basis='raw_consolidated_latest_revision')
        body.update(deepcopy(override))
        return httpx.Response(200,json=body)
    app=create_app(Settings(database=str(tmp_path/'financial.db'),findata_token='source'),
                   http_client=httpx.AsyncClient(transport=httpx.MockTransport(respond)))
    with TestClient(app) as client:
        session=app.state.store.create_session(dict(issuer='https://test.invalid',sub='financial'))
        principal=app.state.store.session(session)['user']['id']
        key=app.state.store.create_key(principal,'financial')['api_key']
        yield client,{'apiKey':key},override,app.state.store,principal


def test_three_financial_reports_preserve_period_types_amounts_and_distinct_facts(gateway):
    client,headers,_,store,principal=gateway
    request=dict(stockCode='600519.SH',beginDate='2024-01-01',endDate='2025-03-31')
    income=client.post('/api/compat/v1/stock/income-statements',json=request,headers=headers)
    assert income.status_code==200,income.text
    row=income.json()['data'][0]
    assert row['netProfit']==90 and row['netProfitParent']==60
    assert row['epsBasic']==2.5 and row['fiscalPeriod']=='12'
    assert row['reportDate']=='2024-12-31' and row['publishDate']=='2025-04-28'
    balance=client.post('/api/compat/v1/stock/balance-sheets',json=request,headers=headers)
    assert balance.status_code==200,balance.text
    row=balance.json()['data'][0]
    assert row['totalEquity']==900 and row['equityParent']==800
    assert row['fiscalPeriod']==12 and row['reportType']=='F'
    assert row['reportPeriodEnd']=='2024-12-31'
    assert 'shareCapital' not in row
    cash=client.post('/api/compat/v1/stock/cash-flows',json=request,headers=headers)
    assert cash.status_code==200,cash.text
    row=cash.json()['data'][0]
    assert row['cfo']==0 and row['cfi']==-20 and row['cff']==5
    assert all('secret' not in response.text for response in (income,balance,cash))
    assert store.usage(principal)['used']==3


@pytest.mark.parametrize('changes',[
    {'source':'market'}, {'value_basis':'normalized_fallback'}, {'date_filter':'announcement_date'},
    {'statement_type':'cf'}, {'units':{'amount':'10k_CNY','eps':'CNY_per_share'}},
    {'total':True}, {'page':2},
    {'items':[dict(ts_code='600000.SH',end_date='2024-12-31',publish_date='2025-04-28',report_type='4',n_income=1)]},
    {'items':[dict(ts_code='600519.SH',end_date='2024-12-31',publish_date='2025-04-28',report_type='2',n_income=1)]},
    {'items':[dict(ts_code='600519.SH',end_date='2024-12-31',publish_date='2025-04-28',report_type='4',n_income=True)]},
])
def test_invalid_financial_provenance_never_consumes_quota(gateway,changes):
    client,headers,override,store,principal=gateway
    override.update(changes)
    result=client.post('/api/compat/v1/stock/income-statements',
                       json=dict(stockCode='600519.SH',beginDate='2024-01-01',endDate='2025-03-31'),headers=headers)
    assert result.status_code==503,result.text
    assert result.json()['code']==50302
    assert store.usage(principal)['used']==0
