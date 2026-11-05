import importlib.util
from pathlib import Path

import pytest

spec = importlib.util.spec_from_file_location("contract_inventory", Path(__file__).parents[1] / "scripts/inventory_contracts.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


def test_inventory_deduplicates_aliases_without_publishing_admin_or_unknown_schemas():
    route = {"get": {"operationId": "stock_master", "responses": {"200": {"content": {"application/json": {"schema": {}}}}}}}
    document = {"paths": {"/api/v1/tushare/stock/basic": route, "/api/v1/findata/stock/basic": route,
                          "/api/v1/cron/run": {"post": {}}}}
    result = module.inventory(document, "findata")
    assert result["operation_count"] == 3
    assert result["canonical_operations_count"] == 2
    assert result["review_candidate_count"] == 1
    assert all(not item["published"] for item in result["operations"])
    stock = next(item for item in result["operations"] if "stock/basic" in item["upstream_path"])
    assert len(stock["aliases"]) == 2
    assert stock["response_schema"] == {}
    assert stock["status"] == "review_required"


def test_inconsistent_brand_aliases_require_explicit_review():
    document = {"paths": {
        "/api/v1/findata/stock/basic": {"get": {"responses": {}}},
        "/api/v1/tushare/stock/basic": {"get": {"parameters": [{"name": "unexpected"}]}}
    }}
    result = module.inventory(document, "findata")
    assert result["review_candidate_count"] == 0
    assert result["operations"][0]["alias_contract_conflict"]


def test_reference_import_keeps_unsupported_contracts_unpublished():
    result = module.reference_inventory([{"method": "POST", "path": "/fund/nav/history", "published": True}])
    assert result["reference_count"] == 1
    assert not result["operations"][0]["published"]
    with pytest.raises(ValueError):
        module.reference_inventory([{"method": "POST", "path": "/x"}] * 2)
