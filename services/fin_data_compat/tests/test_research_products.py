from copy import deepcopy
import pytest
from compat import research_products as r
from compat.registry import Operation
from compat.errors import APIError

def test_exact_directory_methods_and_runtime_enum_correction():
 assert len(r.OPERATIONS)==5
 for spec in r.OPERATIONS:
  op=Operation(**spec);n=int(op.mapper.split('_')[1]);reference=r.REFERENCE[n]
  assert (op.method,op.path)==(reference['method'],reference['path'])
  assert set(op.row.model_fields)==set(reference['responseSchema']['properties']['data']['items']['properties'])
  r.source_params(op,op.request.model_validate(r.example_for(op)))
 op=Operation(**next(s for s in r.OPERATIONS if s['mapper']=='research_167'))
 op.row.model_validate({'stockCode':'600519','investRatingChg':3})
 assert r.REFERENCE[167]['responseSchema']['properties']['data']['items']['properties']['investRatingChg']['enum']==[1]


def test_gateway_rejects_unverified_taxonomy_and_cross_stock():
 op=Operation(**next(s for s in r.OPERATIONS if s['mapper']=='research_166'));q=op.request.model_validate({'stockCode':'600519'})
 body={'source':'native_research_v1','product':166,'items':[{'stockCode':'600519','guid':'AP202611041831416424','date':'2026-11-04','ratingDescription':'优于大市'}],'total':1,'page':1,'page_size':100,'methods':['native'],'security':{'code':'600519','symbol':'600519.SH'}}
 assert r.map_response(op,q,body)['data'][0]['ratingDescription']=='优于大市'
 bad=deepcopy(body);bad['items'][0]['stockCode']='000001'
 with pytest.raises(APIError):r.map_response(op,q,bad)
