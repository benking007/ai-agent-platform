import pytest
from compat import stock_signals_products as m
from compat.registry import Operation
from compat.errors import APIError
from compat.catalog_source import reference_catalog


def test_exact_paths_schemas_latest_subset_and_object_flow_response():
 entries={row['number']:row for row in reference_catalog()['operations']}
 for spec in m.OPERATIONS:
  op=Operation(**spec);n=int(op.mapper.rsplit('_',1)[1]);entry=entries[n]
  assert (op.method,op.path)==(entry['method'],entry['path'])
  row=entry['responseSchema']['properties']['data'];assert set(op.row.model_fields)==set(row.get('items',row)['properties'])
  q=op.request.model_validate(m.example_for(op));m.source_params(op,q)
  data={'stockCode':'600519','date':'2026-11-06','largeNetInflow':3,'superLargeNetInflow':4,'mainNetInflow':7} if n==31 else {'stockCode':'600519','dataSource':1,'esgScore':95.5,'esgLevel':'AAA'}
  body={'source':'native_stock_signals_v1','product':n,'methods':['v1'],'total':1,'page':1,'page_size':100,'items':[data]}
  out=m.map_response(op,q,body)
  assert isinstance(out['data'],dict) if n==31 else isinstance(out['data'],list)
  if n==93:
   with pytest.raises(APIError) as failure:m.source_params(op,op.request.model_validate({'stockCode':'600519','dataSource':2}))
   assert failure.value.code==50301
   with pytest.raises(APIError):m.source_params(op,op.request.model_validate({'stockCode':'600519','dataSource':1,'beginDate':'2026-01-01'}))
   with pytest.raises(APIError):m.map_response(op,q,{**body,'items':[{**data,'publishDate':'2026-09-24'}]})
