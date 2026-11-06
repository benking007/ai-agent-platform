"""True forecast fiscal years, institution denominators and causal revisions."""
from contextlib import closing
import importlib.util,json
from pathlib import Path
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from core.db_connection import get_connection
from core import open_market_products as store,open_market_consensus as consensus
from financial_products.archive import migrate,append
from routes import open_market_consensus_routes as routes

spec=importlib.util.spec_from_file_location('consensus_fixture',Path(__file__).with_name('test_open_market_products.py'))
fixture=importlib.util.module_from_spec(spec);spec.loader.exec_module(fixture)
source=fixture.source


def records():
    output=[]
    for day,eps0,grade in [('20260901',1,'持有'),('20261030',2,'买入')]:
        for org,offset in [('机构甲',0),('机构乙',2)]:
            eps=eps0+offset
            output.append(dict(ts_code='000001.SZ',report_date=day,report_title=org+'真实财年预测',org_name=org,author_name='作者',
                quarter='2026Q4',eps=eps,np=eps*10,op_rt=eps*100,op_pr=eps*20,rating=grade))
    return output


def setup(source,monkeypatch):
    _,path=source
    monkeypatch.setattr(routes,'get_connection',lambda:get_connection(db_path=path))
    with closing(get_connection(db_path=path)) as conn:
        migrate(conn);append(conn,'income',{'ts_code':'000001.SZ','end_date':'20251231','ann_date':'20260420','report_type':'1','revenue':10});conn.commit()
    store.save_snapshot('stock_forecasts','000001.SZ','2020-01-01','2026-11-05',records())
    app=FastAPI();app.include_router(routes.router);return TestClient(app),path


@pytest.mark.parametrize('number',[282,283,284,285])
def test_real_source_contract_calculations_preserve_known_units_and_fiscal_anchor(source,monkeypatch,number):
    client,path=setup(source,monkeypatch)
    query={'stockCodes':['000001'],'beginDate':'2026-10-30','endDate':'2026-10-30'}
    if number==284:query.update(subjectCode=51030,reportType=2)
    response=client.get('/api/open-data/v1/market-consensus/'+str(number),params={'query_json':json.dumps(query)})
    assert response.status_code==200,response.text
    row=response.json()['items'][0]
    if number==282:assert row['reportYear']==2025 and row['consensusEpsFy1']==3 and row['consensusRevenueFy1']==3000000
    elif number==283:assert row['netProfitChgPct1m']==pytest.approx(.5) and row['ratingMomentum1m']==pytest.approx(.25)
    elif number==284:assert row['forecastYear']==2026 and row['estInstNum']==2 and row['consensusEstMean']==3000000 and row['estStd']==1000000
    else:assert row['buyNum']==2 and row['conGrdCoef']==2 and row['attAnaNum']==2 and row['anaMoodIdx']==1
    assert not any('Rank' in key for key in row)


def test_ambiguous_same_day_forecast_or_year_mismatch_never_becomes_consensus(source,monkeypatch):
    client,_=setup(source,monkeypatch);rows=records();rows.append({**rows[-1],'report_title':'同日另一份不同预测','eps':99})
    store.save_snapshot('stock_forecasts','000001.SZ','2020-01-01','2026-11-05',rows)
    query={'stockCodes':['000001'],'beginDate':'2026-10-30','endDate':'2026-10-30'}
    assert client.get('/api/open-data/v1/market-consensus/282',params={'query_json':json.dumps(query)}).status_code==503
    earlier=consensus.cohort(consensus.reports(records(),'000001.SZ'),'2026-09-01')
    assert {row['years'][2026]['eps'] for row in earlier.values()}=={1,3}
    assert consensus.full_values(earlier,2027,'eps') is None
