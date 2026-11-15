"""Prepare an admitted child from frozen platform references, without I/O."""
from __future__ import annotations

import json

from app.db import transaction_scope
from app.time_semantics import utc_now,parse_timestamp

from invstbot_api.agent_gateway.store import GatewayStore
from .contracts import validate,utc_millis
from .child_runtime_store import ChildRuntimeConflict


_KINDS=("input","plan","capabilities","policy","limits","model_binding")
_LINEAGE=("parent_run_id","parent_execution_id","parent_fencing_token","child_id","root_budget_ref","task_slice_ref","depth")


class ChildExecutionBuilder:
    def __init__(self,children,runtime):
        self.children,self.runtime=children,runtime

    @staticmethod
    def _snapshot(conn,child,kind):
        ref=child[kind+"_ref"]
        row=conn.execute("SELECT o.* FROM invstbot_gateway_object o JOIN invstbot_gateway_grant g ON g.object_id=o.object_id "
            "WHERE g.execution_id=? AND o.object_id=? AND o.user_id=? AND o.bot_id=? AND o.run_id=?",
            (child["execution_id"],ref,child["user_id"],child["bot_id"],child["run_id"])).fetchone()
        if row is None or row["kind"]!="snapshot:"+kind:raise ChildRuntimeConflict("CHILD_SCOPE_INVALID")
        return validate("ImmutableSnapshot",GatewayStore.snapshot(row))["body"]

    def prepare(self,execution_id,control_owner):
        with transaction_scope() as conn:
            child=self.children.guard(conn,execution_id)
            lease=parse_timestamp(child["control_lease_until"]) if child["control_lease_until"] else None
            if child["control_owner"]!=control_owner or not lease or lease<=utc_now():raise ChildRuntimeConflict("CHILD_CONTROL_LEASE_LOST")
            old=self.runtime._state(conn,execution_id,locking=True)
            if old:return json.loads(old["descriptor_json"])
            bodies={kind:self._snapshot(conn,child,kind) for kind in _KINDS}
            if bodies["input"]["origin"]!="child" or bodies["input"]["history_seed_ref"] is not None:
                raise ChildRuntimeConflict("CHILD_SCOPE_INVALID")
            plan=bodies["plan"]
            if (len(plan["definition"]["tasks"])!=1 or len(plan["tasks"])!=1
                    or plan["definition"]["tasks"][0]["task_id"]!=child["task_id"]
                    or plan["tasks"][0]["task_state_version"]!=child["task_state_version"]
                    or plan["plan_version"]!=child["plan_version"] or plan["goal_revision"]!=child["goal_revision"]
                    or child["plan_ref"]!=child["task_slice_ref"]):
                raise ChildRuntimeConflict("CHILD_SLICE_INVALID")
            if plan["definition"]["tasks"][0]["kind"] not in {"research","evidence","calculate","verify"}:
                raise ChildRuntimeConflict("CHILD_SLICE_INVALID")
            if bodies["capabilities"]["profile"]!="subagent_slice":raise ChildRuntimeConflict("CHILD_SCOPE_INVALID")
            for tool in bodies["capabilities"]["tools"]:
                if not tool["read_only"] or tool["approval_required"]:
                    raise ChildRuntimeConflict("CHILD_SCOPE_INVALID")
            limits=bodies["limits"]
            if (limits["root_budget_ref"]!=child["root_budget_ref"] or limits["max_children"]
                    or limits["max_child_depth"] or limits["max_parallel_children"]):
                raise ChildRuntimeConflict("CHILD_RECURSION_DENIED")
            parent=conn.execute("SELECT payload_json FROM invstbot_engine_delivery WHERE execution_id=? AND kind='create' ORDER BY created_at LIMIT 1",
                                (child["parent_execution_id"],)).fetchone()
            if parent is None or json.loads(parent["payload_json"])["model_binding_ref"]!=child["model_binding_ref"]:
                raise ChildRuntimeConflict("CHILD_MODEL_POLICY_INVALID")
            body={key:str(child[key]) for key in ("user_id","bot_id","run_id","execution_id","session_id","execution_owner")}
            body.update(protocol_version=1,expected_session_revision=0,fencing_token=int(child["issued_fencing_token"]),
                goal_revision=int(child["goal_revision"]),plan_version=int(child["plan_version"]),
                lease_until=utc_millis(parse_timestamp(child["lease_until"])),
                absolute_expires_at=utc_millis(parse_timestamp(child["absolute_expires_at"])),resume_checkpoint=None,
                **{kind+"_ref":child[kind+"_ref"] for kind in _KINDS})
            body.update({key:(int(child[key]) if key in {"parent_fencing_token","depth"} else str(child[key])) for key in _LINEAGE})
            validate("ChildExecutionCreate",body)
            self.runtime.prepare(conn,child,body)
            return body
