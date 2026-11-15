"""Offline wire validation and RFC8785 hashes shared by all Gateway routes."""
from datetime import datetime, timezone
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re

import jsonschema
from referencing import Registry, Resource
import rfc8785


class GatewayError(Exception):
    def __init__(self, code, status=409, details=None):
        self.code, self.status, self.details = code, status, details or {}
        super().__init__(code)


def canonical(value):
    try:
        return rfc8785.dumps(value)
    except (ValueError, TypeError) as exc:
        raise GatewayError("SCHEMA_INVALID", 422) from exc


def digest(value):
    return hashlib.sha256(canonical(value)).hexdigest()


def canonical_route(key, backend, provider, base_url):
    return {"key":str(key).strip(),"backend":str(backend).strip(),"provider":str(provider).strip().lower(),"base_url":str(base_url).strip().rstrip("/")}


def model_policy_version(key, backend, provider, base_url):
    return "model_policy_" + digest(canonical_route(key,backend,provider,base_url))[:32]


def decode(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError("duplicate JSON key")
            result[key] = value
        return result
    try:
        return json.loads(raw, object_pairs_hook=pairs, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
    except (UnicodeError, ValueError, TypeError) as exc:
        raise GatewayError("SCHEMA_INVALID", 422) from exc


@lru_cache
def schema():
    return json.loads((Path(__file__).resolve().parents[4] / "contracts/harness/v1/schema.json").read_text())


@lru_cache
def validator(name):
    source = schema()
    registry = Registry().with_resource(source["$id"], Resource.from_contents(source))
    checker = jsonschema.FormatChecker()
    @checker.checks("date-time")
    def utc_millis(value):
        if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{3}Z", value):
            return False
        try:
            datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ")
            return True
        except ValueError:
            return False
    return jsonschema.Draft202012Validator({"$ref": source["$id"] + "#/$defs/" + name}, registry=registry, format_checker=checker)


def validate(name, value):
    try:
        validator(name).validate(value)
    except (jsonschema.ValidationError, jsonschema.SchemaError, ValueError, TypeError) as exc:
        raise GatewayError("SCHEMA_INVALID", 422) from exc
    return value


def control_tool_schemas():
    source=schema()
    def expand(value):
        if isinstance(value,list):return [expand(item) for item in value]
        if not isinstance(value,dict):return value
        if "$ref" in value:
            path=value["$ref"]
            if not path.startswith("#/$defs/"):raise GatewayError("SCHEMA_INVALID",422)
            resolved=expand(source["$defs"][path.removeprefix("#/$defs/")])
            return {**resolved,**{k:expand(v) for k,v in value.items() if k!="$ref"}}
        return {k:expand(v) for k,v in value.items()}
    result={item["properties"]["operation"]["const"]:expand(item["properties"]["payload"]) for item in source["$defs"]["PlanCommand"]["oneOf"]}
    for name,definition in (("discover_tools","DiscoverToolsArguments"),("load_tools","LoadToolsArguments"),("ask_user","AskUserArguments"),("read_attachment","ReadAttachmentArguments"),("read_observation","ReadObservationArguments"),("dispatch_child","DispatchChild"),("join_children","JoinChildrenArguments"),("read_child_result","ReadChildResultArguments")):
        if definition in source["$defs"]:result[name]=expand(source["$defs"][definition])
    return result


def plan_snapshot_body(plan):
    """Pure wire projection of the trusted controller's private SQL state."""
    definition={key:plan[key] for key in ("schema_version","goal","must_answer","input_ids")}
    # Upload markers are platform storage plumbing, not runtime filesystem
    # grants. InputSnapshot supplies typed, owned object refs instead.
    definition["goal"]=re.sub(r"\[(?:图片附件|文件附件)[:：][^\]\n]*\]","[附件，见本轮输入引用]",definition["goal"])
    fields={"task_id","title","kind","question_ids","depends_on","required","acceptance","task_revision","supersedes_task_id"}
    definition["tasks"]=[{k:v for k,v in task.items() if k in fields} for task in plan["tasks"]]
    return validate("PlanSnapshotBody",{"definition":definition,"plan_version":plan["plan_version"],"goal_revision":plan["goal_revision"],
        "phase":plan["phase"],"tasks":[task_projection(task) for task in plan["tasks"]]})


def task_projection(task):
    value={k:task[k] for k in ("task_id","task_revision","task_state_version","status","attempts","evidence_refs")}
    refs=[]
    for ref in task.get("artifact_refs") or []:
        ident=ref.get("checkpoint_id") if isinstance(ref,dict) else ref
        validate("Id",ident);refs.append(ident)
    value["artifact_refs"]=refs
    return value


def timestamp():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def scoped_action_id(claims, action_id):
    # Wire IDs stay unchanged in receipts; private root counters need an
    # execution namespace because separate children may choose the same ID.
    return "!child_"+digest([claims["execution_id"],action_id]) if claims.get("child_id") else action_id


def controller(claims):
    if claims.get("child_id"):
        from invstbot_api.harness.children import ChildStore
        from invstbot_api.harness.store import EngineConflict
        try:return ChildStore.controller_for_claims(claims)
        except EngineConflict as exc:raise GatewayError(str(exc),403) from exc
    from app.mybot_turn_controller import TurnController
    return TurnController(int(claims["user_id"]), int(claims["bot_id"]), int(claims["run_id"]),
                          claims["execution_owner"], claims["fencing_token"])
