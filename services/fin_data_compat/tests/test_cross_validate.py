"""Independent samples must overlap and retain units; never print/send a key in a URL."""
import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

spec=importlib.util.spec_from_file_location('cross_validate',Path(__file__).parents[1]/'scripts/cross_validate.py')
module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)


def result(data):
    return dict(http_status=200,response=dict(code=0,data=data))


def test_comparison_respects_explicit_date_case_and_schema_aliases():
    case=dict(keys=['stockCode','reportDate'],fields=['netProfit','fiscalPeriod','exchangeCode'],
              dateFields=['reportDate'],referenceAliases={'reportDate':'reportPeriodEnd'},
              upperFields=['exchangeCode'],numericStringFields=['fiscalPeriod'])
    left=result([dict(stockCode='600519',reportPeriodEnd='2025-12-31 00:00:00',netProfit=90,fiscalPeriod=12,exchangeCode='sh')])
    right=result([dict(stockCode='600519',reportDate='2025-12-31',netProfit=90.0,fiscalPeriod='12',exchangeCode='SH')])
    assert module.compare(case,left,right)['status']=='matched'
    right['response']['data'][0]['netProfit']=900000
    difference=module.compare(case,left,right)
    assert difference['status']=='different'
    assert difference['differences'][0]['field']=='netProfit'


def test_missing_overlap_duplicate_keys_and_provider_errors_never_pass():
    case=dict(keys=['code'],fields=['nav'])
    assert module.compare(case,result([]),result([]))['status']=='no_overlap'
    assert module.compare(case,result([dict(code='1',nav=1)]),result([dict(code='2',nav=1)]))['status']=='no_overlap'
    assert module.compare(case,result([dict(code='1'),dict(code='1')]),result([]))['status']=='shape_mismatch'
    assert module.compare(case,dict(http_status=200,response=dict(code=40002)),result([]))['status']=='reference_unavailable'
    assert not module._equal(True,1,{})


def test_share_snapshots_are_not_compared_to_same_date_period_flows():
    case=dict(keys=['code','date'],fields=['endShare'],referenceFilters={'dataSource':7})
    reference=result([dict(code='1',date='2025-12-31',dataSource=7,endShare=100),
                      dict(code='1',date='2025-12-31',dataSource=4,endShare=120)])
    platform=result([dict(code='1',date='2025-12-31',endShare=100)])
    assert module.compare(case,reference,platform)['status']=='matched'


def test_credentials_only_enter_curl_stdin_and_response_echo_is_redacted(monkeypatch):
    observed={}
    def run(command,**kwargs):
        observed.update(command=command,**kwargs)
        return SimpleNamespace(returncode=0,stdout='{"code":40002,"message":"test-secret"}\n__HTTP__200')
    monkeypatch.setattr(module.subprocess,'run',run)
    data=module.fetch('https://data.example/data','test-secret',dict(method='GET',path='/x',parameters={'date':'2025-01-01'}))
    assert 'test-secret' not in ' '.join(observed['command'])
    assert 'apiKey: test-secret' in observed['input']
    assert 'apiKey=' not in observed['input']
    assert '--insecure' not in observed['command'] and '--location' not in observed['command']
    assert observed['command'][1]=='--disable'
    assert data['response']['message']=='[REDACTED]'
    with pytest.raises(ValueError):module.origin('https://credential:secret@example.com')
    with pytest.raises(ValueError):module.origin('http://public.example.com')


def test_every_default_case_is_a_published_valid_contract():
    import json
    from compat.registry import OPERATIONS
    cases=json.loads((Path(__file__).parents[1]/'contracts/cross_validation_cases.json').read_text())['cases']
    indexed={(op.method,op.path):op for op in OPERATIONS}
    for case in cases:
        op=indexed[(case['method'],case['path'])]
        op.request.model_validate(case['parameters'])
        if op.row:
            assert set(case.get('keys',[])+case.get('fields',[]))<=set(op.row.model_fields)
