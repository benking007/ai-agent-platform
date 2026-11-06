from pathlib import Path
import pytest
from compat import hk_margin_products as m
from compat.registry import Operation
from compat.errors import APIError
from compat.catalog_source import reference_catalog


def test_exact_directory_contracts_and_valid_examples():
 entries={row['number']:row for row in reference_catalog()['operations']}
 assert len(m.OPERATIONS)==5
 for spec in m.OPERATIONS:
  op=Operation(**spec);n=int(op.mapper.rsplit('_',1)[1]);entry=entries[n]
  assert (op.method,op.path)==(entry['method'],entry['path'])
  assert set(op.row.model_fields)==set(entry['responseSchema']['properties']['data']['items']['properties'])
  m.source_params(op,op.request.model_validate(m.example_for(op)))
  if n in {103,104}:
   with pytest.raises(APIError):m.source_params(op,op.request.model_validate({'stockCode':'600519','stockCodes':['600519']}))


def test_native_fields_type_units_and_date_filters_are_checked():
 op=Operation(**next(s for s in m.OPERATIONS if s['mapper']=='hk_margin_103'));q=op.request.model_validate({'stockCode':'920038'})
 body={'source':'native_hk_margin_v1','product':103,'methods':['v1'],'total':1,'page':1,'page_size':100,'items':[{'stockCode':'920038','conversionRatePct':50,'publishDate':'2026-11-05'}]}
 assert m.map_response(op,q,body)['data'][0]['conversionRatePct']==50
 with pytest.raises(APIError):m.map_response(op,q,{**body,'items':[{'stockCode':'920038','conversionRatePct':True,'publishDate':'2026-11-05'}]})
 with pytest.raises(APIError):m.map_response(op,q,{**body,'items':[{'stockCode':'600519','conversionRatePct':50,'publishDate':'2026-11-05'}]})
