"""Frozen identities with explicit independent source-method differences."""
import pytest
from compat import supplementary_products as s
from compat.registry import Operation
from compat.errors import APIError


def operation(n):
    return Operation(**next(spec for spec in s.OPERATIONS if spec['mapper']=='supplementary_api-'+str(n)))


def test_native_contracts_match_directory_and_minimal_examples():
    assert len(s.OPERATIONS)==16
    for spec in s.OPERATIONS:
        op=Operation(**spec);n=int(op.mapper.removeprefix('supplementary_api-'));reference=s.REFERENCE[n]
        assert (op.id,op.method,op.path)==(reference['operationId'],reference['method'],reference['path'])
        data=reference['responseSchema']['properties']['data'];fields=set(data.get('items',data)['properties'])
        assert set(op.row.model_fields)<=fields and set(op.row.model_fields)==s.FIELDS[n]
        assert op.request.model_validate(s.example_for(op))
        assert op.coverage=='partial'


def test_190_independent_correct_stock_semantics_are_explicit():
    op=operation(190)
    assert set(op.row.model_fields)=={'date','totalSocialFinStockBn'}
    assert '亿元' in op.row.model_fields['totalSocialFinStockBn'].description
    assert '增量' in ''.join(s.SOURCE_WARNINGS[190])


def test_193_runtime_documents_per_foreign_currency_without_rewriting_reference():
    op=operation(193)
    assert '每1单位' in op.row.model_fields['exchangeRate'].description
    assert s.REFERENCE[193]['responseSchema']['properties']['data']['items']['properties']['exchangeRate']['description']=='汇率值'


def test_independent_fx_data_shape_and_pagination_are_validated():
    op=operation(193);query=op.request(currencyCode=['JPY'])
    body=dict(source='native_supplementary_v1',product=193,methods=['cfets-per-foreign-unit-v1'],
              page=1,page_size=100,total=1,items=[dict(currencyCode='JPY',date='2026-11-05',exchangeRate=.042283,
                                                    source='CFETS CNY/1JPY; original100JPY/CNY')])
    result=s.map_response(op,query,body)
    assert result['data'][0]['exchangeRate']==.042283
    body['items'][0]['currencyCode']='USD'
    with pytest.raises(APIError):s.map_response(op,query,body)
    body['items'][0]['currencyCode']='JPY';body['page']=True
    with pytest.raises(APIError):s.map_response(op,query,body)


def test_private_or_numeric_boolean_response_fields_are_rejected():
    op=operation(200);query=op.request(indicatorCodes=['601180012'])
    body=dict(source='native_supplementary_v1',product=200,methods=['repo-weight-v1'],page=1,page_size=100,total=1,
              items=[dict(indicatorCode=601180012,dataValue=True)])
    with pytest.raises(APIError):s.map_response(op,query,body)
    body['items'][0]=dict(indicatorCode=601180012,dataValue=1.5,secret='private')
    with pytest.raises(APIError):s.map_response(op,query,body)
