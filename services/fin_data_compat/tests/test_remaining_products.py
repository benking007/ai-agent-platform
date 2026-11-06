"""Exact directory identities, runtime errata and quality/mapping guards."""
import pytest
from compat import remaining_products as r
from compat.registry import Operation
from compat.errors import APIError


def operation(n):return Operation(**next(x for x in r.OPERATIONS if x['mapper']=='remaining_'+str(n)))


def test_all_remaining_operation_identities_and_minimal_examples():
    assert len(r.OPERATIONS)==19
    for spec in r.OPERATIONS:
        op=Operation(**spec);n=int(op.mapper.split('_')[1]);raw=r.REFERENCE[n]
        assert (op.id,op.path,op.method)==(raw['operationId'],raw['path'],raw['method'])
        assert op.request.model_validate(r.example_for(op))
        fields=raw['responseSchema']['properties']['data']['items']['properties']
        assert set(op.row.model_fields)==set(fields)


def test_review_errata_corrects_runtime_without_changing_frozen_reference():
    op=operation(222)
    assert op.request(stockCode='600519').pageSize==5
    with pytest.raises(ValueError):op.request(stockCode='600519',pageSize=6)
    assert op.row(operationalReview='经营原文',publishDate='2026-03-01',reportPeriodEnd='2025-12-31')
    assert r.REFERENCE[222]['responseSchema']['properties']['data']['items']['properties']['operationalReview']['type']=='integer'


def test_source_quality_identity_date_and_boolean_pagination():
    op=operation(192);request=op.request(indCodes=['110232455'],beginDate='2026-09-01',endDate='2026-09-30')
    body=dict(source='native_supplementary_v1',product=192,methods=['official-v1'],page=1,page_size=100,total=1,
              items=[dict(indCode=110232455,indName='城镇社会消费品零售总额当期值',endDt='2026-09-30',dataVal=36077.)])
    assert r.map_response(op,request,body)['data'][0]['dataVal']==36077.
    with pytest.raises(APIError):r.map_response(op,request,{**body,'page':True})
    bad={**body,'items':[{**body['items'][0],'endDt':'2026-10-31'}]}
    with pytest.raises(APIError):r.map_response(op,request,bad)
    bad={**body,'items':[{**body['items'][0],'dataVal':True}]}
    with pytest.raises(APIError):r.map_response(op,request,bad)


def test_etf_source_cannot_return_another_funds_flow():
    op=operation(209);request=op.request(fundCode='510300')
    body=dict(source='native_supplementary_v1',product=209,methods=['EM-etf-v1'],page=1,page_size=100,total=1,
              items=[dict(fundCode='510500',pubDate='2026-11-05',mainNetInflowAmount=10.)])
    with pytest.raises(APIError):r.map_response(op,request,body)
