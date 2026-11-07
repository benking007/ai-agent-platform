"""Published contracts must stay inside the supplied 300-operation directory."""
import json
from pathlib import Path

from compat.registry import DRAFT_OPERATIONS, OPERATIONS, PREFIX, catalog


def test_native_and_draft_states_partition_all_reference_identities():
    from compat.registry import reference
    native={(op.method,op.path) for op in OPERATIONS}
    drafts={(op.method,op.path) for op in DRAFT_OPERATIONS}
    assert len(native)==len(OPERATIONS)
    assert len(drafts)==len(DRAFT_OPERATIONS)
    assert not native & drafts
    assert len(native | drafts)==len(reference()['operations'])==309


def test_published_routes_and_catalog_match_reference_order_and_hierarchy():
    from compat.registry import reference as full_reference
    reference=full_reference()['operations']
    indexed={(op['method'],op['path']):op for op in reference}
    rows=catalog()['operations']
    assert len(rows)==len(reference)==309
    assert [row['id'] for row in rows]==[row['id'] for row in reference]
    for row,source in zip(rows,reference):
        assert row['path']==PREFIX+source['path']
        assert row['method']==source['method']
        assert row['operationId']==source['operationId']
        assert row['categoryPath']==source['categoryPath']
    for op in OPERATIONS:
        source=indexed[(op.method,op.path)]
        assert op.id==source['operationId']
        assert op.name==source['title']
        input_fields=set(source['requestSchema'].get('properties',{}))
        input_fields.update(field['name'] for field in source['parameters'])
        assert set(op.request.model_fields)<=input_fields
        data=source['responseSchema']['properties'].get('data',{})
        if data.get('type')=='array':
            data=data.get('items',{})
        if data.get('type')=='object':
            assert set(op.row.model_fields)<=set(data.get('properties',{}))


def test_openapi_and_catalog_carry_the_same_mapping_version():
    from compat.main import create_app
    app=create_app()
    specification=app.openapi()
    expected=catalog()['version']
    for op in OPERATIONS:
        published=specification['paths'][PREFIX+op.path][op.method.lower()]
        assert published['x-mapping-version']==expected
        assert published['x-reference-id']==op.reference_entry['id']
        assert published['x-category-path']==op.reference_entry['categoryPath']
