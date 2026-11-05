import importlib.util
from pathlib import Path

spec = importlib.util.spec_from_file_location('reference_import',Path(__file__).parents[1]/'scripts/import_reference.py')
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_complete_generated_catalog_preserves_directory_and_300_distinct_operations():
    import json
    catalog=json.loads((Path(__file__).parents[1]/'contracts/reference_catalog.json').read_text())
    operations=catalog['operations']
    assert len(operations)==catalog['reference_total']==300
    assert len(catalog['categoryCounts'])==19
    assert catalog['methodCounts']=={'GET':61,'POST':239}
    assert len({(op['method'],op['path']) for op in operations})==300
    assert [op['number'] for op in operations]==list(range(1,301))
    stock=operations[6]
    assert stock['categoryPath']==['沪深京数据','基础信息','证券资料']
    assert stock['path']=='/stock/basic-info'
    assert 'stockCodes' in stock['requestSchema']['properties']
    special_date=operations[0]
    assert special_date['responseSchema']['properties']['data']['type']=='object'
    assert 'before1Day' in special_date['responseSchema']['properties']['data']['properties']
    assert operations[4]['parameters'][0]['name']=='tDate'
    assert any('枚举值重复' in warning for warning in operations[4]['sourceWarnings'])
    assert any('互斥参数' in warning for warning in operations[6]['sourceWarnings'])
    repeated = [op for op in operations if op['operationId']=='get_index_valuation']
    assert len(repeated)==2
    assert all(any('operationId' in warning for warning in op['sourceWarnings']) for op in repeated)


def test_expanded_field_schema_keeps_nested_array_types_and_requiredness():
    rows=[dict(path='$',type='object',required='是',description='',constraints='',example=''),
          dict(path='data',type='object[]',required='是',description='',constraints='',example=''),
          dict(path='data[].price',type='number<double>',required='是',description='元',constraints='',example='1.2')]
    result=module.expanded_schema(rows)
    assert result['required']==['data']
    assert result['properties']['data']['items']['required']==['price']
    assert result['properties']['data']['items']['properties']['price']['format']=='double'
