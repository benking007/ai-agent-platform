"""Reviewed imports require real facts, provenance and complete exact-query coverage."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
import sqlite3

import pytest

from open_products import store


NOW = datetime(2026, 11, 6, tzinfo=timezone.utc)


class Cursor:
    def __init__(self, raw):
        self.raw = raw

    def execute(self, sql, args=()):
        self.raw.execute(sql.replace("%s", "?"), args)
        return self

    def fetchone(self):
        row = self.raw.fetchone()
        return dict(row) if row is not None else None


class Connection:
    def __init__(self):
        self.raw = sqlite3.connect(":memory:")
        self.raw.row_factory = sqlite3.Row

    def cursor(self):
        return Cursor(self.raw.cursor())

    def commit(self):
        self.raw.commit()


@pytest.fixture
def database():
    connection = Connection()
    store.initialize(connection)
    yield connection
    connection.raw.close()


@pytest.fixture
def artifact():
    return {
        "apiId": "api-293",
        "request": {"bondCode": "110059", "beginDate": "2025-01-01", "endDate": "2025-12-31"},
        "response": {
            "code": 0, "message": "ok", "pageNum": 1, "pageSize": 100, "totalCount": 2,
            "data": [
                {"bondCode": "110059", "rating": "AAA", "ratingDate": "2025-01-03"},
                {"bondCode": "110059", "rating": "AAA", "ratingDate": "2025-06-20"},
            ],
        },
        "metadata": {
            "source": "isolated-test-fixture", "sourceRef": "fixture:ratings",
            "licenseRef": "fixture-only", "mappingVersion": "test-v1",
            "methodology": "unaltered published rating", "approvedBy": "test-reviewer",
            "collectedAt": "2026-11-05T10:00:00Z", "expiresAt": "2026-11-07T10:00:00Z",
            "coverage": "complete",
            "fieldUnits": {"bondCode": "text", "rating": "rating label", "ratingDate": "date"},
            "evidence": [{"sourceRef": "fixture:ratings", "locator": "ratings[0:2]"}],
        },
    }


def test_complete_window_serves_exact_pagination_and_rejects_uncollected_query(database, artifact):
    published = store.publish(database, artifact, now=NOW)
    query = {**artifact["request"], "pageNum": 2, "pageSize": 1}
    result = store.read(database, "api-293", query, now=NOW)
    assert result["revision"] == published["revision"]
    assert result["response"]["totalCount"] == 2
    assert result["response"]["data"][0]["ratingDate"] == "2025-06-20"
    with pytest.raises(LookupError):
        store.read(database, "api-293", {**query, "bondCode": "113052"}, now=NOW)
    later = store.read(database, "api-293", query, now=datetime(2027, 11, 8, tzinfo=timezone.utc))
    assert later["revision"] == published["revision"]
    database.raw.execute("UPDATE open_product_publication SET response_json='{}'")
    with pytest.raises(ValueError, match="checksum"):
        store.read(database, "api-293", query, now=NOW)


@pytest.mark.parametrize("failure", ["evidence", "units", "identity", "page", "empty", "future"])
def test_incomplete_or_unverifiable_imports_never_publish(database, artifact, failure):
    candidate = deepcopy(artifact)
    if failure == "evidence":
        candidate["metadata"]["evidence"] = [{}]
    elif failure == "units":
        candidate["metadata"]["fieldUnits"]["rating"] = ""
    elif failure == "identity":
        candidate["response"]["data"] = [{"bondCode": "110059"}]
        candidate["response"]["totalCount"] = 1
    elif failure == "page":
        candidate["response"]["totalCount"] = 3
    elif failure == "empty":
        candidate["response"].update(data=[], totalCount=0)
    elif failure == "future":
        candidate["metadata"]["collectedAt"] = "2026-11-07T00:00:00Z"
    with pytest.raises(ValueError):
        store.publish(database, candidate, now=NOW)
    assert database.raw.execute("SELECT COUNT(*) FROM open_product_publication").fetchone()[0] == 0


def test_contract_compilers_stay_identical_and_pagination_is_not_nullable():
    source = Path(__file__).resolve().parents[1]
    gateway = source.parent / "fin_data_compat/compat/reference_models.py"
    assert (source / "open_products/contracts.py").read_bytes() == gateway.read_bytes()
    request = store.MODELS["api-293"][0]
    with pytest.raises(ValueError):
        request.model_validate({"bondCode": "110059", "pageSize": None})
    with pytest.raises(ValueError):
        request.model_validate({"bondCode": "110059", "pageSize": 501})
    assert request.model_validate({"bondCode": "110059"}).pageSize == 100
