#!/usr/bin/env python3
"""Build a reviewable inventory from pinned upstream OpenAPI snapshots.

This command reads files only. Every imported operation remains unpublished
until its data source, semantics, response and adapter have been reviewed.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

HTTP_METHODS = {"get", "post", "put", "patch", "delete", "head", "options", "trace"}
LEGACY = "/api/v1/tushare"
CANONICAL = "/api/v1/findata"


def canonical_path(path):
    if path == LEGACY or path.startswith(LEGACY + "/"):
        return CANONICAL + path[len(LEGACY):]
    return path


def response_schema(operation):
    success = (operation.get("responses") or {}).get("200") or {}
    content = success.get("content") or {}
    return (content.get("application/json") or {}).get("schema") or {}


def inventory(spec, source):
    if not isinstance(spec, dict) or not isinstance(spec.get("paths"), dict):
        raise ValueError("A complete OpenAPI document with paths is required")
    grouped = {}
    operation_count = 0
    for path, methods in sorted(spec["paths"].items()):
        if not isinstance(path, str) or not path.startswith("/") or not isinstance(methods, dict):
            raise ValueError("Invalid OpenAPI path")
        for method, operation in sorted(methods.items()):
            if method not in HTTP_METHODS:
                continue
            if not isinstance(operation, dict):
                raise ValueError("Invalid OpenAPI operation")
            operation_count += 1
            canonical = canonical_path(path) if source == "findata" else path
            key = (method, canonical)
            schema = response_schema(operation)
            public_read = method == "get" and (
                (source == "findata" and canonical.startswith(CANONICAL + "/"))
                or canonical.startswith("/api/open-data/v1/")
            )
            item = {
                "source": source, "method": method.upper(), "upstream_path": canonical,
                "upstream_operation_id": operation.get("operationId"),
                "summary": operation.get("summary") or "",
                "request_parameters": methods.get("parameters", []) + operation.get("parameters", []),
                "request_body": operation.get("requestBody"),
                "response_schema": schema,
                "contract_kind": "passthrough" if "/raw/" in canonical else "needs_review",
                "candidate_public_read": public_read,
                "status": "review_required" if public_read else "internal_or_unclassified",
                "published": False, "aliases": [path], "alias_contract_conflict": False,
            }
            if key not in grouped:
                grouped[key] = item
                continue
            previous = grouped[key]
            previous["aliases"].append(path)
            if (previous["response_schema"] != schema
                    or previous["request_parameters"] != item["request_parameters"]
                    or previous["request_body"] != item["request_body"]):
                previous["alias_contract_conflict"] = True
                previous["candidate_public_read"] = False
                previous["status"] = "alias_conflict"
    records = list(grouped.values())
    return {
        "source": source,
        "paths_count": len(spec["paths"]), "operation_count": operation_count,
        "canonical_operations_count": len(records),
        "review_candidate_count": sum(item["candidate_public_read"] for item in records),
        "components": spec.get("components", {}), "operations": records,
    }


def reference_inventory(value):
    if isinstance(value, dict):
        value = value.get("apis", value.get("items"))
    if not isinstance(value, list):
        raise ValueError("Reference extract must be an array or contain apis/items")
    seen = set()
    records = []
    for item in value:
        if not isinstance(item, dict):
            raise ValueError("Invalid reference entry")
        method, path = str(item.get("method") or "").upper(), item.get("path")
        if method.lower() not in HTTP_METHODS or not isinstance(path, str) or not path.startswith("/"):
            raise ValueError("Every reference needs a method and absolute path")
        key = method, path
        if key in seen:
            raise ValueError(f"Duplicate reference operation {method} {path}")
        seen.add(key)
        records.append({**item, "status": "review_required", "published": False})
    return {"reference_count": len(records), "operations": records}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--findata-openapi", type=Path)
    parser.add_argument("--ifund-openapi", type=Path)
    parser.add_argument("--reference-extract", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    output = {"schema_version": 1, "upstreams": []}
    for source, path in (("findata", args.findata_openapi), ("ifund", args.ifund_openapi)):
        if path:
            output["upstreams"].append(inventory(json.loads(path.read_text()), source))
    if args.reference_extract:
        output["reference"] = reference_inventory(json.loads(args.reference_extract.read_text()))
    if not output["upstreams"] and "reference" not in output:
        parser.error("Provide at least one upstream snapshot or reference extract")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(output, ensure_ascii=False, indent=2) + "\n")
    print(f"Inventory written to {args.output}")


if __name__ == "__main__":
    main()
