"""Offline publication, immutable revisions, exact-query coverage and read-only serving.

This is deliberately not a provider proxy. A query can only return a previously
validated, reviewed and unexpired complete result, including an explicit empty
result. Uncollected queries are unavailable, never fabricated empty successes.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from datetime import datetime, timezone
import uuid
from functools import lru_cache

from .contracts import models

ROOT = Path(__file__).parent
ENTRIES = {x["id"]: x for x in json.loads((ROOT / "reference.json").read_text())["operations"]}
@lru_cache(maxsize=32)
def compiled_models(api_id):
    return models(ENTRIES[api_id])


class _Models:
    def __getitem__(self, api_id):
        return compiled_models(api_id)


MODELS = _Models()
MAX_ARTIFACT_BYTES = 12_000_000
MAX_ROWS = 100000


def canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def selector(api_id, query):
    request = MODELS[api_id][0].model_validate(query)
    values = request.model_dump(mode="json", exclude_none=True)
    values.pop("pageNum", None)
    values.pop("pageSize", None)
    encoded = canonical(values)
    return encoded, hashlib.sha256(encoded.encode()).hexdigest()


def initialize(conn, *, mysql=False):
    """Explicit operator migration only. Never called by query or app startup."""
    cur = conn.cursor()
    cur.execute("""CREATE TABLE IF NOT EXISTS open_product_publication (
        api_id VARCHAR(20) NOT NULL, selector_hash VARCHAR(64) NOT NULL,
        revision VARCHAR(40) NOT NULL, request_json LONGTEXT NOT NULL,
        response_json LONGTEXT NOT NULL, metadata_json LONGTEXT NOT NULL,
        published_at VARCHAR(32) NOT NULL, expires_at VARCHAR(32) NOT NULL,
        checksum VARCHAR(64) NOT NULL, row_count INTEGER NOT NULL,
        PRIMARY KEY (api_id,selector_hash,revision)
    )""" + (" ENGINE=InnoDB DEFAULT CHARSET=utf8mb4" if mysql else ""))
    conn.commit()


def utc(value):
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("publication times require an explicit timezone")
    return parsed.astimezone(timezone.utc)


def publish(conn, artifact, *, now=None):
    now = now or datetime.now(timezone.utc)
    if len(canonical(artifact).encode()) > MAX_ARTIFACT_BYTES:
        raise ValueError("artifact exceeds bounded import size")
    if set(artifact) != {"apiId", "request", "response", "metadata"}:
        raise ValueError("unexpected artifact fields")
    api_id = artifact["apiId"]
    if api_id not in ENTRIES:
        raise ValueError("unknown product")
    meta = artifact["metadata"]
    if meta.get("coverage")!="complete":
        raise ValueError("only explicitly complete query windows can be published")
    for name in ("source", "sourceRef", "licenseRef", "mappingVersion", "methodology", "approvedBy", "collectedAt", "expiresAt"):
        if not isinstance(meta.get(name), str) or not meta[name].strip():
            raise ValueError("review metadata missing: " + name)
    if not isinstance(meta.get("fieldUnits"), dict) or not meta["fieldUnits"]:
        raise ValueError("explicit fieldUnits required; use text/date/unitless where applicable")
    if any(not isinstance(value,str) or not value.strip() or len(value)>1024 for value in meta["fieldUnits"].values()):
        raise ValueError("fieldUnits must contain explicit nonempty unit descriptions")
    if not isinstance(meta.get("evidence"), list) or not meta["evidence"]:
        raise ValueError("source evidence required")
    for evidence in meta["evidence"]:
        if (not isinstance(evidence,dict) or not isinstance(evidence.get("sourceRef"),str)
                or not evidence["sourceRef"].strip() or not isinstance(evidence.get("locator"),str)
                or not evidence["locator"].strip()):
            raise ValueError("each evidence item requires its actual sourceRef and locator")
    if not (utc(meta["collectedAt"]) <= now < utc(meta["expiresAt"])):
        raise ValueError("collection is in future or publication expired")
    encoded, digest = selector(api_id, artifact["request"])
    response = MODELS[api_id][1].model_validate(artifact["response"]).model_dump(mode="json", exclude_none=True)
    if response.get("code") != 0 or "data" not in response:
        raise ValueError("only successful, complete data products can be published")
    data = response["data"]
    total = len(data) if isinstance(data, list) else 1
    if total > MAX_ROWS:
        raise ValueError("split the collection window, do not truncate")
    if "totalCount" in ENTRIES[api_id]["responseSchema"].get("properties", {}):
        if response.get("totalCount") != total:
            raise ValueError("artifact must contain every result, not a single upstream page")
    # The evidence must identify the exact output field set. This catches partial
    # source mappings which otherwise satisfy optional reference properties.
    facts = data if isinstance(data, list) else [data]
    if not facts and not str(meta.get("emptyReason","")).strip():
        raise ValueError("verified empty products require an explicit emptyReason")
    if facts and isinstance(facts[0], dict):
        for row in facts:
            if not row or any(key not in meta["fieldUnits"] for key in row):
                raise ValueError("all published fields require explicit unit/meaning evidence")
            identity={"stockCode","stockName","fundCode","fundName","indexCode","indexName","bondCode","bondName","cbCode","cbName","industryCode","industryName","conceptCode","conceptName","date","endDate","publishDate","tradeDate","reportDate","reportPeriodEnd","guid","reportId","newsId","announcementId"}
            if not any(k not in identity and v not in (None,"") for k,v in row.items()):
                raise ValueError("identity-only placeholder is not a fact product")
    body = canonical(response)
    checksum = hashlib.sha256(body.encode()).hexdigest()
    revision = uuid.uuid4().hex
    cur = conn.cursor()
    cur.execute("""INSERT INTO open_product_publication
        (api_id,selector_hash,revision,request_json,response_json,metadata_json,
         published_at,expires_at,checksum,row_count) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
        (api_id,digest,revision,encoded,body,canonical(meta),now.isoformat(),utc(meta["expiresAt"]).isoformat(),checksum,total))
    conn.commit()
    return {"apiId": api_id, "revision": revision, "checksum": checksum, "rows": total}


def read(conn, api_id, query, *, now=None):
    now = now or datetime.now(timezone.utc)
    encoded, digest = selector(api_id, query)
    cur = conn.cursor()
    cur.execute("""SELECT request_json,response_json,metadata_json,checksum,revision,expires_at
        FROM open_product_publication WHERE api_id=%s AND selector_hash=%s
        ORDER BY published_at DESC,revision DESC LIMIT 1""", (api_id,digest))
    row = cur.fetchone()
    if row is None or row["request_json"] != encoded or utc(row["expires_at"]) <= now:
        raise LookupError("product_window_incomplete")
    body = row["response_json"]
    if hashlib.sha256(body.encode()).hexdigest() != row["checksum"]:
        raise ValueError("publication checksum mismatch")
    response = MODELS[api_id][1].model_validate(json.loads(body)).model_dump(mode="json", exclude_none=True)
    if "totalCount" in response:
        page = query.get("pageNum", 1) or 1
        size = query.get("pageSize", 100) or 100
        total = len(response["data"])
        response.update(data=response["data"][(page-1)*size:page*size],pageNum=page,pageSize=size,totalCount=total)
    return {"source": "reviewed_product", "apiId": api_id, "selectorHash": digest,
            "revision": row["revision"], "expiresAt": row["expires_at"], "response": response}
