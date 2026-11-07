"""Keep the offline source audit aligned with reference identities and runtime bindings."""

from collections import Counter
import hashlib
import json
from pathlib import Path, PurePosixPath

from compat.registry import MAPPING_VERSION, OPERATIONS


SERVICE_ROOT = Path(__file__).resolve().parents[1]
REPOSITORY_ROOT = SERVICE_ROOT.parents[1]
REFERENCE_PATH = SERVICE_ROOT / "contracts/reference_catalog.json"
AUDIT_PATH = SERVICE_ROOT / "contracts/source_readiness.json"
IDENTITY_FIELDS = ("id", "number", "operationId", "method", "path", "categoryPath")


def _read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def _response_fields(operation):
    schema = operation.response.model_json_schema()
    definitions = schema.get("$defs", {})

    def dereference(value):
        reference = value.get("$ref", "")
        if reference.startswith("#/$defs/"):
            return definitions[reference.rsplit("/", 1)[-1]]
        return value

    data = dereference(schema["properties"]["data"])
    if "items" in data:
        data = dereference(data["items"])
    return list(data.get("properties", {}))


def test_audit_preserves_all_reference_identities_order_and_hierarchy():
    reference = _read(REFERENCE_PATH)
    audit = _read(AUDIT_PATH)
    actual = audit["operations"]
    expected = reference["operations"]

    assert len(actual) == len(expected) == 300
    assert len({row["id"] for row in actual}) == 300
    assert len({(row["method"], row["path"]) for row in actual}) == 300
    for row, source in zip(actual, expected):
        assert {key: row[key] for key in IDENTITY_FIELDS} == {
            key: source[key] for key in IDENTITY_FIELDS
        }
        assert row["title"] == source["title"]
        assert row["sourceWarnings"] == source["sourceWarnings"]
        assert row["reason"] and row["next_action"]
        assert row["readiness"] in audit["definitions"]

    assert audit["reference_catalog_sha256"] == hashlib.sha256(
        REFERENCE_PATH.read_bytes()
    ).hexdigest()
    assert audit["summary"]["by_readiness"] == dict(
        Counter(row["readiness"] for row in actual)
    )


def test_audit_published_snapshot_matches_current_operations_and_schemas():
    audit = _read(AUDIT_PATH)
    audited_identities = {(row["method"], row["path"]) for row in audit["operations"]}
    published = {
        (op.method, op.path): op
        for op in OPERATIONS
        if (op.method, op.path) in audited_identities
    }
    actual_bindings = set()

    for row in audit["operations"]:
        identity = (row["method"], row["path"])
        snapshot = row["published"]
        operation = published.get(identity)
        assert snapshot["mapping_version"] == MAPPING_VERSION
        expected_status = (
            "unpublished"
            if operation is None
            else "full" if operation.coverage == "full" else "partial"
        )
        assert snapshot["status"] == expected_status, row["id"]
        assert snapshot["current_request_fields"] == (
            list(operation.request.model_fields) if operation else []
        )
        assert snapshot["current_response_fields"] == (
            _response_fields(operation) if operation else []
        )
        assert snapshot["implementation_note"] == (
            operation.description if operation else None
        )
        assert snapshot["source_path"] == (
            operation.source_path if operation else None
        )
        assert snapshot["upstream"] == (operation.upstream if operation else None)
        if operation:
            actual_bindings.add(identity)

    assert actual_bindings == set(published)
    assert audit["summary"]["by_publication"] == dict(
        Counter(row["published"]["status"] for row in audit["operations"])
    )


def test_local_evidence_files_and_anchors_exist_without_external_checkouts():
    audit = _read(AUDIT_PATH)
    local_evidence = 0
    external_evidence = 0
    external_anchors = {}

    for row in audit["operations"]:
        assert row["evidence"], row["id"]
        for evidence in row["evidence"]:
            path = PurePosixPath(evidence["path"])
            assert not path.is_absolute() and ".." not in path.parts
            assert evidence["anchor"] and evidence["finding"]
            assert isinstance(evidence["line"], int) and evidence["line"] > 0
            assert evidence["repository"] in {"ai-platform", "ifund"}

            if evidence["repository"] == "ifund":
                # External iFund evidence was reviewed separately. CI must not
                # need the reviewer's checkout or a deployed source database.
                external_evidence += 1
                external_anchors.setdefault(evidence["path"], set()).add(
                    evidence["anchor"]
                )
                continue

            source = (REPOSITORY_ROOT / evidence["path"]).resolve()
            assert source.is_relative_to(REPOSITORY_ROOT)
            assert source.is_file(), evidence
            assert evidence["anchor"] in source.read_text(encoding="utf-8"), evidence
            local_evidence += 1

    assert local_evidence > 0 and external_evidence > 0
    review = audit["external_evidence_review"]
    assert review["repository"] == "ifund"
    assert review["verification"] == "manual_static_code_review"
    assert {
        item["path"]: set(item["anchors"]) for item in review["files"]
    } == external_anchors
    for item in review["files"]:
        assert len(item["sha256"]) == 64
        assert all(char in "0123456789abcdef" for char in item["sha256"])


def test_next_thirty_priorities_are_unique_unpublished_and_consistently_ranked():
    audit = _read(AUDIT_PATH)
    priorities = audit["priority_next_30"]
    unpublished_count = sum(row["published"]["status"] == "unpublished" for row in audit["operations"])
    assert len(priorities) == len(set(priorities)) == min(30, unpublished_count)
    assert audit["summary"]["priority_count"] == len(priorities)
    indexed = {row["id"]: row for row in audit["operations"]}

    for rank, identifier in enumerate(priorities, 1):
        assert indexed[identifier]["published"]["status"] == "unpublished"
        assert indexed[identifier]["priority_rank"] == rank
    assert {
        row["id"] for row in audit["operations"] if row["priority_rank"] is not None
    } == set(priorities)
