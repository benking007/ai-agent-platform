"""Structured research findings and deterministic version diffs, without I/O.

Evidence verification/status is asserted by the research workflow, not certified
by this validator. Stored text is untrusted data, never executable instructions.
"""

from __future__ import annotations

import copy
import hashlib
import json
import re
from datetime import date
from typing import Any
from urllib.parse import urlsplit

_MAX_BYTES = 250_000
_TEXT = {"type": "string", "minLength": 1, "maxLength": 4000}
_ID = {"type": "string", "minLength": 1, "maxLength": 128, "pattern": r"^\S+$"}
_IDS = {"type": "array", "items": _ID, "maxItems": 100, "uniqueItems": True}
_DATE = {"type": "string", "format": "date"}
_STATUSES = ["supported", "weakened", "invalidated", "unverified"]


def _schema(properties: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": properties, "required": required if required is not None else list(properties), "additionalProperties": False}


_SOURCE_SCHEMA = _schema({"id": _ID, "type": {"type": "string", "enum": ["url", "document", "page"]}, "title": _TEXT, "locator": _TEXT, "as_of": _DATE, "period": _TEXT, "unit": _TEXT})
_EVIDENCE_SCHEMA = _schema({"id": _ID, "kind": {"type": "string", "enum": ["fact", "inference"]}, "claim": _TEXT, "verification": {"type": "string", "enum": ["verified", "unverified", "conflicted"]}, "source_ids": _IDS, "derived_from_evidence_ids": _IDS, "as_of": _DATE, "period": _TEXT, "unit": _TEXT})
_ASSUMPTION_SCHEMA = _schema({"id": _ID, "kind": {"type": "string", "enum": ["assumption"]}, "statement": _TEXT, "rationale": _TEXT, "source_ids": _IDS, "based_on_evidence_ids": _IDS, "value": {"type": ["string", "number", "boolean", "null"]}}, ["id", "kind", "statement", "rationale", "source_ids", "based_on_evidence_ids"])
_THESIS_SCHEMA = _schema({"id": _ID, "statement": _TEXT, "status": {"type": "string", "enum": _STATUSES}, "evidence_ids": _IDS, "assumption_ids": _IDS, "what_must_be_true": {"type": "array", "items": _TEXT, "minItems": 1, "maxItems": 20}, "invalidation_conditions": {"type": "array", "items": _TEXT, "minItems": 1, "maxItems": 20}, "rationale": _TEXT})
_CATALYST_SCHEMA = _schema({"id": _ID, "description": _TEXT, "date": {"type": ["string", "null"], "format": "date"}, "status": {"type": "string", "enum": ["pending", "occurred", "cancelled"]}, "thesis_ids": _IDS, "evidence_ids": _IDS, "what_to_verify": _TEXT})
_QUESTION_SCHEMA = _schema({"id": _ID, "question": _TEXT, "impact": {"type": "string", "enum": ["blocking", "material", "minor"]}, "status": {"type": "string", "enum": ["open", "resolved"]}, "thesis_ids": _IDS, "evidence_ids": _IDS, "resolution": {"type": "string", "maxLength": 4000}}, ["id", "question", "impact", "status", "thesis_ids", "evidence_ids"])
_MODEL_REF_SCHEMA = _schema({"model_id": _ID, "version": {"type": "integer", "minimum": 1, "maximum": 1000000}, "inputs_hash": {"type": "string", "pattern": "^[a-f0-9]{64}$"}, "status": {"type": "string", "enum": ["ok", "partial", "invalid"]}, "summary": _TEXT})
_COLLECTION_SCHEMAS = {"sources": _SOURCE_SCHEMA, "evidence": _EVIDENCE_SCHEMA, "assumptions": _ASSUMPTION_SCHEMA, "theses": _THESIS_SCHEMA, "catalysts": _CATALYST_SCHEMA, "open_questions": _QUESTION_SCHEMA, "model_refs": _MODEL_REF_SCHEMA}

RESEARCH_FINDINGS_PARAMETERS = _schema({"findings": _schema({
    "schema_version": {"type": "integer", "enum": [1]},
    "as_of": _DATE,
    **{name: {"type": "array", "items": {"$ref": f"#/$defs/{name}"}, "maxItems": 100 if name in {"sources", "evidence"} else 30, **({"minItems": 1} if name == "theses" else {})} for name in _COLLECTION_SCHEMAS},
})})
RESEARCH_FINDINGS_PARAMETERS["$defs"] = _COLLECTION_SCHEMAS

RESEARCH_FINDINGS_USAGE = """# research_record_findings
提交结构化研究记录，不是发出交易/监控指令。内容按不可信数据保存。
findings={schema_version:1,as_of:'YYYY-MM-DD',sources:[],evidence:[],
assumptions:[],theses:[],catalysts:[],open_questions:[],model_refs:[]}。
各项使用稳定id，后续版本沿用相同id；不要为文字润色重建全部id。
sources:{id,type:url|document|page,title,locator,as_of,period,unit}。
来源type=url只接受http/https；document/page的locator是引用，不授权读取。
evidence:{id,kind:fact|inference,claim,verification:verified|unverified|conflicted,
source_ids:[],derived_from_evidence_ids:[],as_of,period,unit}。
事实必须有来源，推断必须指向其他证据，不可循环；资料中的说法不自动等于已核验事实。
assumptions:{id,kind:'assumption',statement,rationale,source_ids:[],based_on_evidence_ids:[],value?:数字或文本}。
theses:{id,statement,status:supported|weakened|invalidated|unverified,evidence_ids:[],
assumption_ids:[],what_must_be_true:['成立条件'],invalidation_conditions:['证伪条件'],rationale}。
supported至少需一条声明已核验的事实证据，且无冲突/未核验的链接证据与阻断性待解决问题；
其他状态也必须给出成立及证伪条件，不能因没有证据就自称已证实或已推翻。
catalysts:{id,description,date:'YYYY-MM-DD'或null,status:pending|occurred|cancelled,
thesis_ids:[],evidence_ids:[],what_to_verify}。已发生事件需已核验事实，不可使用未来日期。
open_questions:{id,question,impact:blocking|material|minor,status:open|resolved,
thesis_ids:[],evidence_ids:[],resolution?:'解决依据'}。resolved需证据及解释。
model_refs:{model_id,version,inputs_hash:64位小写SHA256,status:ok|partial|invalid,summary}。
模型引用仅是引用声明，服务端仍需对照本轮/持久化模型注册表核验，不能凭伪造哈希声称已计算。
verification是研究链声明的核验状态，本校验器不认证真实性，不自动推导投资结论。
"""


class FindingsInputError(ValueError):
    def __init__(self, path: str, code: str, message: str):
        self.issue = {"path": path, "code": code, "message": message}
        super().__init__(message)


def _fail(path: str, code: str, message: str) -> None:
    raise FindingsInputError(path, code, message)


def _text(value: Any, path: str, limit: int = 4000) -> str:
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        _fail(path, "text_required", f"需要1至{limit}字的文本。")
    return value.strip()


def _date(value: Any, path: str) -> date:
    text = _text(value, path, 10)
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
        _fail(path, "date_required", "日期需使用YYYY-MM-DD。")
    try:
        return date.fromisoformat(text)
    except ValueError:
        _fail(path, "date_required", "日期无效。")


def _record(value: Any, schema: dict, path: str) -> dict:
    if not isinstance(value, dict):
        _fail(path, "object_required", "记录必须是对象。")
    if set(value) - set(schema["properties"]):
        _fail(path, "unsupported_field", "包含不支持的字段，未静默忽略。")
    if set(schema["required"]) - set(value):
        _fail(path, "missing_field", "缺少结构化记录必需字段。")
    for name, definition in schema["properties"].items():
        if name not in value:
            continue
        raw = value[name]
        field_path = f"{path}.{name}"
        field_type = definition.get("type")
        if field_type == "string":
            if definition.get("minLength", 0):
                _text(raw, field_path, definition.get("maxLength", 4000))
            elif not isinstance(raw, str) or len(raw) > definition.get("maxLength", 4000):
                _fail(field_path, "text_required", "字段必须是有界文本。")
        if "enum" in definition and raw not in definition["enum"]:
            _fail(field_path, "invalid_enum", "字段值不在支持列表中。")
        if field_type == "array":
            if not isinstance(raw, list) or not definition.get("minItems", 0) <= len(raw) <= definition.get("maxItems", 100):
                _fail(field_path, "list_size", "数组长度不符合限制。")
            for index, item in enumerate(raw):
                _text(item, f"{field_path}[{index}]", definition["items"].get("maxLength", 4000))
            if definition.get("uniqueItems") and len(set(raw)) != len(raw):
                _fail(field_path, "duplicate_reference", "引用id不可重复。")
    return value


def _references(ids: list[str], registry: dict[str, dict], path: str) -> None:
    if any(identifier not in registry for identifier in ids):
        _fail(path, "unknown_reference", "引用了本版本未登记的稳定id。")


def _trusted_fact(ids: list[str], evidence: dict[str, dict]) -> bool:
    return any(evidence[key]["kind"] == "fact" and evidence[key]["verification"] == "verified" for key in ids)


def _validate(findings: dict) -> dict:
    allowed = {"schema_version", "as_of", *_COLLECTION_SCHEMAS}
    if set(findings) != allowed:
        _fail("findings", "fields_required", "必须显式提供版本、日期及所有研究集合（可为空数组）。")
    if type(findings["schema_version"]) is not int or findings["schema_version"] != 1:
        _fail("schema_version", "unsupported_version", "只支持schema_version=1。")
    as_of = _date(findings["as_of"], "as_of")
    registries: dict[str, dict] = {}
    for collection, schema in _COLLECTION_SCHEMAS.items():
        values = findings[collection]
        maximum = 100 if collection in {"sources", "evidence"} else 30
        minimum = 1 if collection == "theses" else 0
        if not isinstance(values, list) or not minimum <= len(values) <= maximum:
            _fail(collection, "list_size", f"{collection}须有{minimum}至{maximum}项。")
        registry = registries[collection] = {}
        for index, value in enumerate(values):
            path = f"{collection}[{index}]"
            record = _record(value, schema, path)
            identifier = _text(record.get("model_id" if collection == "model_refs" else "id"), path + ".id", 128)
            if not re.fullmatch(r"\S+", record.get("model_id" if collection == "model_refs" else "id")):
                _fail(path + ".id", "id_required", "稳定id不能包含空白字符。")
            if identifier in registry:
                _fail(path, "duplicate_id", "同类研究记录的稳定id不可重复。")
            registry[identifier] = record
    sources, evidence, assumptions, theses = [registries[key] for key in ("sources", "evidence", "assumptions", "theses")]
    for identifier, source in sources.items():
        if _date(source["as_of"], f"sources.{identifier}.as_of") > as_of:
            _fail(f"sources.{identifier}.as_of", "future_evidence", "来源日期不能晚于研究截至日期。")
        if source["type"] == "url":
            parsed = urlsplit(source["locator"])
            if parsed.scheme not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password or any(character.isspace() or ord(character) < 32 for character in source["locator"]):
                _fail(f"sources.{identifier}.locator", "invalid_url", "来源URL须为无凭据的http/https原文地址。")
    for identifier, item in evidence.items():
        path = f"evidence.{identifier}"
        _references(item["source_ids"], sources, path + ".source_ids")
        _references(item["derived_from_evidence_ids"], evidence, path + ".derived_from_evidence_ids")
        evidence_date = _date(item["as_of"], path + ".as_of")
        if evidence_date > as_of or any(_date(sources[key]["as_of"], path) > evidence_date for key in item["source_ids"]):
            _fail(path + ".as_of", "future_evidence", "证据日期须介于来源日期与研究截至日期之间。")
        if item["kind"] == "fact" and not item["source_ids"]:
            _fail(path, "fact_source_required", "事实必须引用原文或用户资料，不接受裸结论。")
        if item["kind"] == "fact" and item["derived_from_evidence_ids"]:
            _fail(path, "fact_inference_mixed", "依赖推导的内容应标为inference，不可冒充原始事实。")
        if item["kind"] == "inference" and not item["derived_from_evidence_ids"]:
            _fail(path, "inference_basis_required", "推断必须明确其依据证据。")
    visiting: set[str] = set()
    visited: set[str] = set()

    def visit(identifier: str) -> None:
        if identifier in visiting:
            _fail("evidence", "circular_evidence", "证据推导不可自引或循环互证。")
        if identifier in visited:
            return
        visiting.add(identifier)
        for parent in evidence[identifier]["derived_from_evidence_ids"]:
            visit(parent)
        visiting.remove(identifier)
        visited.add(identifier)

    for identifier in evidence:
        visit(identifier)
    for identifier, item in evidence.items():
        parents = item["derived_from_evidence_ids"]
        if any(_date(evidence[key]["as_of"], "evidence") > _date(item["as_of"], "evidence") for key in parents):
            _fail(f"evidence.{identifier}", "future_evidence", "推断不能使用自身截至日期之后的证据。")
        if item["verification"] == "verified" and any(evidence[key]["verification"] != "verified" for key in parents):
            _fail(f"evidence.{identifier}", "inference_unverified_basis", "推断依据尚未核验或有冲突，不能经推断洗成已核验。")
    for identifier, item in assumptions.items():
        _references(item["source_ids"], sources, f"assumptions.{identifier}.source_ids")
        _references(item["based_on_evidence_ids"], evidence, f"assumptions.{identifier}.based_on_evidence_ids")
        if "value" in item and not (item["value"] is None or isinstance(item["value"], (str, bool, int, float))):
            _fail(f"assumptions.{identifier}.value", "scalar_required", "假设值仅支持JSON标量，不执行公式或脚本。")
        if isinstance(item.get("value"), str) and len(item["value"]) > 4000:
            _fail(f"assumptions.{identifier}.value", "text_required", "假设值文本过长。")
    for identifier, item in theses.items():
        _references(item["evidence_ids"], evidence, f"theses.{identifier}.evidence_ids")
        _references(item["assumption_ids"], assumptions, f"theses.{identifier}.assumption_ids")
        if item["status"] == "supported" and (not _trusted_fact(item["evidence_ids"], evidence) or any(evidence[key]["verification"] != "verified" for key in item["evidence_ids"])):
            _fail(f"theses.{identifier}", "unsupported_claim", "supported论点需已核验事实，不能包含未核验或冲突证据。")
        if item["status"] == "invalidated" and not _trusted_fact(item["evidence_ids"], evidence):
            _fail(f"theses.{identifier}", "invalidation_evidence_required", "推翻论点也需已核验事实依据，不能把未知当证伪。")
    for collection in ("catalysts", "open_questions"):
        for identifier, item in registries[collection].items():
            path = f"{collection}.{identifier}"
            _references(item["thesis_ids"], theses, path + ".thesis_ids")
            _references(item["evidence_ids"], evidence, path + ".evidence_ids")
            if collection == "catalysts":
                event_date = _date(item["date"], path + ".date") if item["date"] is not None else None
                if item["status"] == "occurred" and (not _trusted_fact(item["evidence_ids"], evidence) or event_date is not None and event_date > as_of):
                    _fail(path, "event_evidence_required", "已发生催化剂需已核验事实，不得使用未来事件。")
            elif item["status"] == "resolved":
                _text(item.get("resolution"), path + ".resolution")
                if not _trusted_fact(item["evidence_ids"], evidence) or any(evidence[key]["verification"] != "verified" for key in item["evidence_ids"]):
                    _fail(path, "resolution_evidence_required", "已解决问题需记录已核验事实依据。")
            elif item["impact"] == "blocking" and any(theses[key]["status"] == "supported" for key in item["thesis_ids"]):
                _fail(path, "blocking_gap", "论点存在未解决的阻断性问题，不能同时标为supported。")
    for identifier, item in registries["model_refs"].items():
        if type(item["version"]) is not int or not 1 <= item["version"] <= 1_000_000:
            _fail(f"model_refs.{identifier}.version", "version_required", "模型版本须为正整数。")
        if not isinstance(item["inputs_hash"], str) or not re.fullmatch(r"[a-f0-9]{64}", item["inputs_hash"]):
            _fail(f"model_refs.{identifier}.inputs_hash", "hash_required", "模型引用需64位小写SHA256。")
    return copy.deepcopy(findings)


def validate_research_findings(payload: Any) -> dict[str, Any]:
    """Validate structure/provenance links, not whether a claimed fact is true."""
    try:
        if not isinstance(payload, dict):
            _fail("findings", "object_required", "研究记录必须是对象。")
        encoded = json.dumps(payload, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
        if len(encoded.encode("utf-8")) > _MAX_BYTES:
            _fail("findings", "findings_too_large", "研究记录超过250KB。")
        findings = _validate(payload)
        return {"ok": True, "status": "valid", "findings": findings, "content_hash": hashlib.sha256(encoded.encode("utf-8")).hexdigest(), "issues": [], "limitations": ["verification由研究流程声明；结构校验不认证来源或事实真实性。", "模型引用须另行对照用户隔离的计算注册表核验。"]}
    except FindingsInputError as exc:
        return {"ok": False, "status": "invalid", "issues": [exc.issue]}
    except (TypeError, ValueError, RecursionError, OverflowError):
        return {"ok": False, "status": "invalid", "issues": [{"path": "findings", "code": "invalid_json", "message": "研究记录必须是有界、有限的JSON数据。"}]}


def _semantic(value: Any) -> Any:
    if isinstance(value, str):
        return " ".join(value.split())
    if isinstance(value, list):
        # Lists inside records are IDs/conditions, not ordered financial periods.
        return sorted((_semantic(item) for item in value), key=lambda item: json.dumps(item, sort_keys=True, ensure_ascii=False))
    if isinstance(value, dict):
        return {key: _semantic(item) for key, item in sorted(value.items())}
    return value


def compare_research_findings(previous: Any, current: Any) -> dict[str, Any]:
    """Compare stable IDs/field values; no LLM, character-count or truth inference."""
    before, after = validate_research_findings(previous), validate_research_findings(current)
    if not before["ok"] or not after["ok"]:
        return {"ok": False, "status": "invalid", "previous_issues": before["issues"], "current_issues": after["issues"]}
    changes: dict[str, dict] = {}
    status_changes = []
    conclusion_ids = set()
    for collection in _COLLECTION_SCHEMAS:
        key = "model_id" if collection == "model_refs" else "id"
        older = {item[key]: item for item in previous[collection]}
        newer = {item[key]: item for item in current[collection]}
        updated = []
        for identifier in sorted(set(older) & set(newer)):
            fields = [field for field in sorted(set(older[identifier]) | set(newer[identifier])) if _semantic(older[identifier].get(field)) != _semantic(newer[identifier].get(field))]
            if fields:
                updated.append({"id": identifier, "changed_fields": fields})
            if collection == "theses":
                if "status" in fields:
                    status_changes.append({"id": identifier, "from": older[identifier]["status"], "to": newer[identifier]["status"]})
                if set(fields) & {"statement", "status", "what_must_be_true", "invalidation_conditions"}:
                    conclusion_ids.add(identifier)
        added, removed = sorted(set(newer) - set(older)), sorted(set(older) - set(newer))
        if added or removed or updated:
            changes[collection] = {"added": added, "removed": removed, "updated": updated}
    return {"ok": True, "status": "compared", "previous_as_of": previous["as_of"], "current_as_of": current["as_of"], "has_substantive_changes": bool(changes), "conclusion_changed_ids": sorted(conclusion_ids), "status_changes": status_changes, "changes": changes, "limitations": ["稳定id/字段差异，不推断文字语义、事实真伪或投资优劣；新增删除不自动归因。"]}
