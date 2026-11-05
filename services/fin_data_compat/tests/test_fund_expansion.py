"""Second-batch fund contracts preserve actual source semantics and row counts."""
from dataclasses import replace
import json
from pathlib import Path

import pytest

from compat import contracts as c
from compat import fund_expansion as f
from compat.errors import APIError
from compat.registry import Operation, OPERATIONS


def operation(mapper):
    return Operation(**next(item for item in f.OPERATIONS if item['mapper'] == mapper))


def validated(mapper, row):
    op = operation(mapper)
    return op.row.model_validate(f.project(mapper, row)).model_dump(exclude_none=True)


def test_new_fund_bindings_match_exact_reference_method_path_fields_and_shape():
    reference = json.loads((Path(__file__).parents[1] / 'contracts/reference_catalog.json').read_text())
    indexed = {(op['method'], op['path']): op for op in reference['operations']}
    for spec in f.OPERATIONS:
        op = Operation(**spec)
        source = indexed[op.method, op.path]
        assert op.id == source['operationId']
        assert op.coverage == 'partial'
        assert set(op.request.model_fields) <= set(source['requestSchema']['properties'])
        response = source['responseSchema']['properties']['data']
        assert response['type'] == 'array'
        assert set(op.row.model_fields) <= set(response['items']['properties'])
        assert op.paginated == ('totalCount' in source['responseSchema']['properties'])
    for identity, changes in f.OVERRIDES.items():
        original = next(op for op in OPERATIONS if op.id == identity)
        op = replace(original, **changes)
        source = indexed[op.method, op.path]
        assert set(op.request.model_fields) <= set(source['requestSchema']['properties'])
        assert set(op.row.model_fields) <= set(source['responseSchema']['properties']['data']['items']['properties'])


def test_fee_preserves_fixed_zero_percentage_without_inventing_execution_or_currency():
    row = validated('fundx_fee', {'fund_code': '110011', 'fund_name': '样例基金',
                                 'fee_kind': '管理费', 'fee_percent': 0, 'source': 'tushare'})
    assert row['chargeRateMin'] == row['chargeRateMax'] == 0
    assert row['chargeUnit'] == 6
    assert 'isExecuted' not in row and 'chargeCurrency' not in row and 'publishDate' not in row
    with pytest.raises(APIError):
        f.project('fundx_fee', {'fund_code': '110011', 'fee_percent': float('nan')})


def test_share_snapshot_is_exact_end_point_not_inferred_flow_or_aggregated_alias():
    raw = {'fund_code': '110011', 'trade_date': '2026-11-04', 'share_type': 'fund_total',
           'share_unit': '10k_shares', 'source_field': 'fd_share', 'share_value': 1234.5}
    row = validated('fundx_shares', raw)
    assert row['endShare'] == 12345000
    assert row['dataSource'] == 7
    assert row['endDate'] == '2026-11-04'
    assert not {'beginShare', 'subscribeShare', 'redeemShare', 'totalEndShare', 'isConsolidated'} & row.keys()
    with pytest.raises(APIError):
        f.project('fundx_shares', {**raw, 'share_unit': 'shares'})
    with pytest.raises(APIError):
        f.project('fundx_shares', {**raw, 'share_type': 'exchange_float'})
    real_decimal = validated('fundx_shares', {**raw, 'share_value': '170448.164700'})
    assert real_decimal['endShare'] == 1704481647.0


@pytest.mark.parametrize(('kind', 'expected'), [('股票型', 1), ('指数型-股票', 1), ('指数型-固收', 2),
                                               ('QDII-普通股票', 3), ('混合型-灵活', 5),
                                               ('货币型', 6), ('FOF-稳健型', 8)])
def test_categories_only_map_the_reviewed_first_level(kind, expected):
    row = validated('fundx_category', {'fund_code': '110011', 'type': kind})
    assert row['fundTypeL1Code'] == expected
    assert 'fundTypeL2Code' not in row and 'investmentType' not in row


def test_unknown_category_is_quality_failure_not_empty_placeholder():
    with pytest.raises(APIError) as error:
        f.project('fundx_category', {'fund_code': '110011', 'type': '新产品'})
    assert error.value.code == 50301


def test_performance_uses_existing_annual_risk_units_without_second_percent_conversion():
    row = validated('fundx_performance', {'fund_code': '110011', 'fund_name': '基金', 'trade_date': '2026-11-04',
                                        'return_1m': 5.2, 'return_since_inception': 50,
                                        'volatility_1y': 23.5, 'sharpe_1y': 1.2, 'max_drawdown_1y': 8.5})
    assert row['return1m'] == 5.2 and row['returnSinceInception'] == 50
    assert row['volatilityAnn1y'] == 23.5 and row['sharpeRatio1y'] == 1.2 and row['maxDrawdown1y'] == 8.5
    assert 'endDate' not in row and 'alphaReturn1y' not in row


def test_manager_filters_and_comanaged_segments_are_preserved():
    op = next(item for item in f.OPERATIONS if item['mapper'] == 'fundx_manager_basic')
    request = f.ManagerBasicRequest(fundCodes=['110011', '000001'], isIncumbent=0)
    params = f.source_params(Operation(**op), request)
    assert params['fund_codes'] == '110011,000001' and params['is_current'] == 0
    row = validated('fundx_manager_basic', {'fund_code': '110011', 'managers': '甲 乙', 'is_current': 1,
                                          'start_date': '2020-01-02', 'end_date': None})
    assert row['fundManagerName'] == '甲 乙' and row['isIncumbent'] == 1
    assert row['startDate'] == '2020-01-02'
    assert 'gender' not in row and 'fundManagerCode' not in row
    original = next(op for op in OPERATIONS if op.id == 'list_fund_mgr_perf')
    op = replace(original, **f.OVERRIDES[original.id])
    params = f.source_params(op, f.ManagerRequest(fundCode='110011', managerName='甲 乙', employmentStatus=0))
    assert params['manager_name'] == '甲 乙' and params['is_current'] == 0
    with pytest.raises(ValueError):
        f.ManagerRequest(fundCode='110011', fundCodes=['000001'])


def test_master_exchange_codes_follow_each_reference_and_do_not_treat_benchmark_text_as_code():
    raw = {'fund_code': '510300', 'name': '基金简称', 'fund_full_name': '基金全称', 'type': '指数型-股票',
           'ts_code': '510300.SH', 'market': 'E', 'status': 'L', 'fund_category': '契约型开放式',
           'custodian': '托管银行', 'management': '基金管理公司', 'benchmark': '沪深300指数收益率95%',
           'found_date': '20100101', 'due_date': None}
    basic = f.FundRow.model_validate(f.project('fundx_fund', raw)).model_dump(exclude_none=True)
    all_funds = f.AllFundRow.model_validate(f.project('fundx_fund_all', raw)).model_dump(exclude_none=True)
    assert basic['exchangeCode'] == 'SH' and all_funds['exchangeCode'] == 'S'
    assert basic['custodianName'] == '托管银行' and basic['managementCompanyName'] == '基金管理公司'
    assert basic['fundNameFull'] == '基金全称' and basic['listStatus'] == '1'
    assert basic['fundType'] == 2
    assert 'benchmarkCode' not in basic and 'isEtf' not in basic


def test_listing_does_not_relabel_actual_issued_amount_as_target_or_invent_currency():
    row = validated('fundx_listing', {'fund_code': '110011', 'issue_date': '2010-01-01', 'issue_amount': 10,
                                     'par_value': 1, 'management_fee': 1.2})
    assert row['issueStartDate'] == '2010-01-01' and row['managementFee'] == 1.2
    assert 'issueTotalShare' not in row and 'currencyCode' not in row and 'issueStatusCode' not in row


def test_extension_dispatch_leaves_unrelated_operations_to_other_mappers():
    original = next(op for op in OPERATIONS if op.id == 'get_stock_basic_info')
    assert f.source_params(original, c.StockRequest(stockCode='000001')) is None
    assert f.project('price', {}) is None


@pytest.mark.parametrize('mapper', ['fundx_nav', 'fundx_adjusted_nav', 'fundx_returns',
                                   'fundx_performance', 'fundx_listing'])
def test_placeholder_rows_are_quality_failures_not_successful_records(mapper):
    with pytest.raises(APIError) as error:
        f.project(mapper, {'fund_code': '110011', 'fund_name': '基金', 'trade_date': '2026-11-04'})
    assert error.value.code == 50301


@pytest.mark.parametrize(('mapper', 'bad_row'), [
    ('fundx_nav', {'nav': True}), ('fundx_adjusted_nav', {'adj_nav': False}),
    ('fundx_returns', {'return_1m': True}), ('fundx_performance', {'volatility_1y': True}),
    ('fundx_fee', {'fee_percent': False}), ('fundx_listing', {'par_value': True}),
    ('fundx_shares', {'share_unit': '10k_shares', 'share_type': 'fund_total',
                     'source_field': 'fd_share', 'share_value': True}),
])
def test_boolean_is_not_a_financial_number(mapper, bad_row):
    with pytest.raises(APIError) as error:
        f.project(mapper, {'fund_code': '110011', 'trade_date': '2026-11-04', **bad_row})
    assert error.value.code == 50301


@pytest.mark.parametrize('value', [1.0, 0.0, True, False, '1.0', None])
def test_ambiguous_manager_status_is_a_quality_failure(value):
    with pytest.raises(APIError) as error:
        f.project('fundx_manager_basic', {'fund_code': '110011', 'managers': '甲', 'is_current': value})
    assert error.value.code == 50301


@pytest.mark.parametrize('value', [1.0, True, '1', -1, 2])
def test_manager_request_requires_an_exact_integer_enum(value):
    with pytest.raises(ValueError):
        f.ManagerBasicRequest(fundCode='110011', isIncumbent=value)
    with pytest.raises(ValueError):
        f.ManagerRequest(fundCode='110011', employmentStatus=value)
