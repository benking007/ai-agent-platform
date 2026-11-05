"""Gateway validation over actual new ifund parser/SQLite source envelopes."""
import json
from pathlib import Path

import pytest

from compat import fund_products as funds
from compat.registry import Operation

PROOF = json.loads((Path(__file__).parent/'fixtures/fund-additional-source-envelopes-20261106.json').read_text())


@pytest.mark.parametrize('number', sorted(int(value) for value in PROOF['products']))
def test_actual_source_envelopes_match_only_the_implemented_contract_fields(number):
    spec = next(value for value in funds.OPERATIONS if value['mapper'] == f'fundp_{number}')
    op = Operation(**spec)
    sample = PROOF['products'][str(number)]
    request = op.request.model_validate(sample['query'])
    result = funds.map_response(op, request, sample['source'])
    assert result['data'] and result['code'] == 0
    rows = result['data'] if isinstance(result['data'], list) else [result['data']]
    assert all(set(row) <= funds.ADDITIONAL_FIELDS[number] for row in rows)
    assert set(op.row.model_fields) == funds.ADDITIONAL_FIELDS[number]
    if number == 238:
        assert rows[0]['subscribeLimit'] == 50000
        assert 't2' not in op.row.model_fields
    if number == 265:
        assert 'staffHoldingRatio' not in rows[0]
    if number == 269:
        assert len(rows) == 15
        assert sum('returnYtd' in row for row in rows) == 12
        assert sum('marketCap' in row for row in rows) == 3
