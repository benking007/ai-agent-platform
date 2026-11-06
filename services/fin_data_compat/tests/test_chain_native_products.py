import pytest
from compat import chain_native_products as m
from compat.registry import Operation
from compat.errors import APIError

def test_original_contract_directory_and_documented_native_namespace():
 assert len(m.OPERATIONS)==4
 for spec in m.OPERATIONS:
  op=Operation(**spec);n=int(op.mapper.rsplit('_',1)[1]);e=m.REFERENCE[n]
  assert (op.path,op.method)==(e['path'],e['method'])
  assert set(op.row.model_fields)==set(e['responseSchema']['properties']['data']['items']['properties'])
  m.source_params(op,op.request.model_validate(m.example_for(op)))
 op=Operation(**next(s for s in m.OPERATIONS if s['mapper']=='chain_native_289'))
 with pytest.raises(APIError):m.source_params(op,op.request.model_validate({'futureCode':'CA','futureCodes':['CA']}))
