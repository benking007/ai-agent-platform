"""Frozen public identities, selectors and strict financial response mapping."""
import pytest
from compat import tail_products as t
from compat.registry import Operation
from compat.errors import APIError

def op(number):
    return Operation(**next(s for s in t.OPERATIONS if s['mapper']=='tail_'+str(number)))

def test_examples_and_paths():
    for spec in t.OPERATIONS:
        item=Operation(**spec)
        assert item.request.model_validate(t.example_for(item))
        assert item.reference_entry['path']==item.path

def test_exact_bond_and_strict_pagination():
    item=op(298);query=item.request(bondCode='020005')
    body=dict(source='native_supplementary_v1',product=298,methods=['official-tail-v1'],page=1,page_size=100,total=1,
              items=[dict(bondCode='020005',publishDate='2026-11-05',modifiedDuration=5.09,dirtyPrice=109.9389)])
    assert t.map_response(item,query,body)['data'][0]['modifiedDuration']==5.09
    body['page']=True
    with pytest.raises(APIError):t.map_response(item,query,body)
    body['page']=1;body['items'][0]['bondCode']='999999'
    with pytest.raises(APIError):t.map_response(item,query,body)

def test_missing_or_duplicate_selectors_fail():
    item=op(288)
    with pytest.raises((APIError,ValueError)):t.source_params(item,item.request())
    with pytest.raises((APIError,ValueError)):t.source_params(item,item.request(futureCodes=['CU','CU']))
