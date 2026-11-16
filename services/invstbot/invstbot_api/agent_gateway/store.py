"""Durable objects, grants, one-use permits, calls and replay. No startup DDL."""
from __future__ import annotations
import hashlib
import base64
import binascii
import copy
import json
import secrets
import time
import uuid

from app.db import get_conn, transaction_scope, _is_mysql_conn
from app.mybot_harness_binding import get_execution_binding
from .contract import canonical, controller, decode, digest, GatewayError, timestamp, validate, scoped_action_id
from .ledger import _active_execution,validate_frozen_pricing,_json as pricing_json,_transaction_retry


class GatewayStore:
    def __init__(self, *, clock=time.time, max_blob_bytes=8*1024*1024, max_run_bytes=64*1024*1024, max_run_objects=512):
        self.clock, self.max_blob_bytes, self.max_run_bytes, self.max_run_objects = clock, max_blob_bytes, max_run_bytes, max_run_objects

    def guard(self, conn, claims):
        ctrl = controller(claims)
        if claims.get("child_id"):
            from invstbot_api.harness.children import ChildStore
            ChildStore.guard(conn,claims["execution_id"],expected_claims=claims)
            return ctrl._guard(conn)
        state = ctrl._guard(conn)
        from .microapp_tools import is_micro_state
        if is_micro_state(state):
            from invstbot_api.harness.microapp_store import guard_micro_domain
            guard_micro_domain(conn,ctrl.run_id)
        _active_execution(conn, ctrl, claims["execution_id"])
        binding = get_execution_binding(conn, claims["execution_id"], locking=True)
        if (state["goal_revision"] != claims["goal_revision"] or state["active_plan_version"] != claims["plan_version"]
                or any(binding[k] != claims[k] for k in ("session_id", "capabilities_ref", "policy_ref", "limits_ref"))):
            raise GatewayError("STALE_FENCE")
        return state

    @staticmethod
    def execution(conn,execution_id,locking=False):
        row=get_execution_binding(conn,execution_id,locking=locking)
        if row is not None:return row
        from invstbot_api.harness.children import ChildStore
        return ChildStore.get(conn,execution_id,locking=locking)

    def root_limits(self,claims):
        if not claims.get("child_id"):
            return self.get_snapshot(claims,claims["limits_ref"],expected_kind="limits")["body"]
        from invstbot_api.harness.children import ChildStore,_snapshot
        with transaction_scope() as conn:
            row=ChildStore.guard(conn,claims["execution_id"],expected_claims=claims)
            parent=get_execution_binding(conn,row["parent_execution_id"],locking=True)
            return _snapshot(conn,parent["limits_ref"],row["user_id"],row["bot_id"],row["run_id"],"limits")

    def _put(self, conn, uid, bid, rid, kind, raw, *, revision=1, ref=None, key=None):
        if len(raw) > self.max_blob_bytes:
            raise GatewayError("BLOB_TOO_LARGE", 413)
        sha = hashlib.sha256(raw).hexdigest()
        if key is not None:
            row = conn.execute("SELECT * FROM invstbot_gateway_object WHERE user_id=? AND run_id=? AND kind=? AND request_key=?",
                               (uid, rid, kind, key)).fetchone()
            if row:
                if row["sha256"] != sha or int(row["bot_id"]) != bid:
                    raise GatewayError("IDEMPOTENCY_CONFLICT")
                self.assert_available(row)
                return dict(row)
        ref = ref or "obj_" + uuid.uuid4().hex
        validate("Id", ref)
        old = conn.execute("SELECT * FROM invstbot_gateway_object WHERE object_id=?", (ref,)).fetchone()
        if old:
            if (old["user_id"],old["bot_id"],old["run_id"],old["kind"],old["revision"],old["sha256"]) != (uid,bid,rid,kind,revision,sha):
                raise GatewayError("IDEMPOTENCY_CONFLICT")
            self.assert_available(old)
            return dict(old)
        total = conn.execute("SELECT COUNT(*) AS n,COALESCE(SUM(bytes_count),0) AS b FROM invstbot_gateway_object WHERE user_id=? AND run_id=?", (uid, rid)).fetchone()
        if total["n"] >= self.max_run_objects or total["b"] + len(raw) > self.max_run_bytes:
            raise GatewayError("OBJECT_QUOTA", 429)
        conn.execute("INSERT INTO invstbot_gateway_object(object_id,user_id,bot_id,run_id,kind,revision,sha256,bytes_count,body,request_key,created_at) VALUES(?,?,?,?,?,?,?,?,?,?,?)",
                     (ref,uid,bid,rid,kind,revision,sha,len(raw),base64.b64encode(raw).decode("ascii"),key,timestamp()))
        return dict(conn.execute("SELECT * FROM invstbot_gateway_object WHERE object_id=?", (ref,)).fetchone())

    @staticmethod
    def blob_ref(row):
        return {"object_id":row["object_id"],"sha256":row["sha256"],"bytes":row["bytes_count"]}

    @staticmethod
    def assert_available(row):
        from invstbot_api.retention import RETIRED_BODY
        body=row['body']
        if isinstance(body,bytes):body=body.decode('ascii',errors='ignore')
        if isinstance(body,str) and body==RETIRED_BODY+row['sha256']:raise GatewayError('OBJECT_RETIRED',410)

    @staticmethod
    def raw(row):
        # The legacy MysqlConnection wrapper decodes every bytes column as
        # UTF-8, including BLOB. Store ASCII base64 so binary/image hashes are
        # lossless without changing any shared DB adapter behavior.
        GatewayStore.assert_available(row)
        try:raw=base64.b64decode(row["body"],validate=True)
        except (ValueError,TypeError,binascii.Error) as exc:raise GatewayError("OBJECT_INTEGRITY") from exc
        if len(raw)!=int(row["bytes_count"]) or hashlib.sha256(raw).hexdigest()!=row["sha256"]:
            raise GatewayError("OBJECT_INTEGRITY")
        return raw

    @staticmethod
    def snapshot(row):
        return {"ref":row["object_id"],"kind":row["kind"].removeprefix("snapshot:"),"revision":row["revision"],"sha256":row["sha256"],"body":decode(GatewayStore.raw(row))}

    def publish_snapshot(self, user_id, bot_id, run_id, kind, body, revision=1, ref=None):
        from app.mybot_turn_store import _owned
        candidate = {"ref":ref or "snapshot_" + uuid.uuid4().hex,"kind":kind,"revision":revision,"sha256":digest(body),"body":body}
        validate("ImmutableSnapshot", candidate)
        with transaction_scope() as conn:
            _owned(conn,int(user_id),int(bot_id),int(run_id),locking=True)
            row = self._put(conn,int(user_id),int(bot_id),int(run_id),"snapshot:"+kind,canonical(body),revision=revision,ref=candidate["ref"])
            return self.snapshot(row)

    def register_model_pricing(self,model_binding_ref,pricing_snapshot):
        """Trusted platform registrar; no public or runtime write endpoint."""
        with transaction_scope() as conn:
            row=conn.execute("SELECT * FROM invstbot_gateway_object WHERE object_id=?",(model_binding_ref,)).fetchone()
            if not row or row["kind"]!="snapshot:model_binding":raise GatewayError("OBJECT_NOT_FOUND",404)
            body=self.snapshot(row)["body"]
            price=validate_frozen_pricing(pricing_snapshot,body["model"])
            if body["price_version"]!=price["version"]:raise GatewayError("MODEL_PRICE_CHANGED")
            old=conn.execute("SELECT pricing_json FROM invstbot_gateway_model_price WHERE model_binding_ref=?",(model_binding_ref,)).fetchone()
            if old:
                if decode(old["pricing_json"])!=price:raise GatewayError("IDEMPOTENCY_CONFLICT")
                return
            conn.execute("INSERT INTO invstbot_gateway_model_price(model_binding_ref,pricing_json) VALUES(?,?)",(model_binding_ref,pricing_json(price)))

    def model_pricing(self,claims,model_binding_ref):
        with transaction_scope() as conn:
            self.guard(conn,claims)
            row=self._get(conn,claims,model_binding_ref)
            if row["kind"]!="snapshot:model_binding":raise GatewayError("OBJECT_NOT_FOUND",404)
            model=self.snapshot(row)["body"]
            price=conn.execute("SELECT pricing_json FROM invstbot_gateway_model_price WHERE model_binding_ref=?",(model_binding_ref,)).fetchone()
            if not price:raise GatewayError("MODEL_PRICING_UNAVAILABLE",503)
            price=validate_frozen_pricing(decode(price["pricing_json"]),model["model"])
            if model["price_version"]!=price["version"]:raise GatewayError("MODEL_PRICE_CHANGED")
            return price

    def publish_blob(self, user_id, bot_id, run_id, kind, raw, *, ref=None, key=None):
        from app.mybot_turn_store import _owned
        if kind not in {"model_payload","tool_result","artifact"}:
            raise GatewayError("SCHEMA_INVALID",422)
        with transaction_scope() as conn:
            _owned(conn,int(user_id),int(bot_id),int(run_id),locking=True)
            return self.blob_ref(self._put(conn,int(user_id),int(bot_id),int(run_id),kind,bytes(raw),ref=ref,key=key))

    @_transaction_retry
    def grant_ref(self, execution_id, ref, kind="snapshot"):
        with transaction_scope() as conn:
            execution = self.execution(conn,execution_id,locking=True)
            row = conn.execute("SELECT * FROM invstbot_gateway_object WHERE object_id=?"+(' FOR UPDATE' if _is_mysql_conn(conn) else ''), (ref,)).fetchone()
            if not execution or not row or (row["user_id"],row["bot_id"]) != (execution["user_id"],execution["bot_id"]):
                raise GatewayError("CAPABILITY_DENIED",403)
            if (kind == "snapshot") != row["kind"].startswith("snapshot:"):
                raise GatewayError("SCHEMA_INVALID",422)
            self.assert_available(row)
            conn.execute("INSERT OR IGNORE INTO invstbot_gateway_grant(execution_id,object_id,created_at) VALUES(?,?,?)",(execution_id,ref,timestamp()))

    def _get(self, conn, claims, ref):
        row = conn.execute("SELECT o.* FROM invstbot_gateway_object o JOIN invstbot_gateway_grant g ON g.object_id=o.object_id WHERE g.execution_id=? AND o.object_id=? AND o.user_id=? AND o.bot_id=?",
            (claims["execution_id"],ref,int(claims["user_id"]),int(claims["bot_id"]))).fetchone()
        if row is None:
            raise GatewayError("OBJECT_NOT_FOUND",404)
        return dict(row)

    def get_snapshot(self, claims, ref, *, expected_kind=None):
        with transaction_scope() as conn:
            self.guard(conn,claims)
            row = self._get(conn,claims,ref)
            if not row["kind"].startswith("snapshot:") or expected_kind and row["kind"] != "snapshot:"+expected_kind:
                raise GatewayError("OBJECT_NOT_FOUND",404)
            return validate("ImmutableSnapshot",self.snapshot(row))

    def get_blob(self, claims, ref):
        with transaction_scope() as conn:
            self.guard(conn,claims)
            row = self._get(conn,claims,ref if isinstance(ref,str) else ref["object_id"])
            if row["kind"].startswith("snapshot:"):
                raise GatewayError("OBJECT_NOT_FOUND",404)
            if isinstance(ref,dict) and self.blob_ref(row) != ref:
                raise GatewayError("OBJECT_INTEGRITY")
            raw = self.raw(row)
            if hashlib.sha256(raw).hexdigest() != row["sha256"]:
                raise GatewayError("OBJECT_INTEGRITY")
            return raw

    def read_owned_blob(self,user_id,bot_id,run_id,execution_id,ref):
        """Trusted Control/audit read after closure; never renews I/O rights."""
        from app.mybot_turn_store import _owned
        with get_conn() as conn:
            _owned(conn,int(user_id),int(bot_id),int(run_id))
            execution=self.execution(conn,execution_id)
            if not execution or (execution["user_id"],execution["bot_id"],execution["run_id"])!=(int(user_id),int(bot_id),int(run_id)):
                raise GatewayError("OBJECT_NOT_FOUND",404)
            claims={"user_id":str(user_id),"bot_id":str(bot_id),"run_id":str(run_id),"execution_id":execution_id}
            row=self._get(conn,claims,ref if isinstance(ref,str) else ref["object_id"])
            if isinstance(ref,dict) and self.blob_ref(row)!=ref:raise GatewayError("OBJECT_INTEGRITY")
            raw=self.raw(row)
            if hashlib.sha256(raw).hexdigest()!=row["sha256"]:raise GatewayError("OBJECT_INTEGRITY")
            return raw

    control_read_blob=read_owned_blob

    def control_read_snapshot(self,user_id,bot_id,run_id,execution_id,ref):
        self.read_owned_blob(user_id,bot_id,run_id,execution_id,ref)
        with get_conn() as conn:
            row=conn.execute("SELECT * FROM invstbot_gateway_object WHERE object_id=?",(ref,)).fetchone()
            if not row["kind"].startswith("snapshot:"):raise GatewayError("OBJECT_NOT_FOUND",404)
            return validate("ImmutableSnapshot",self.snapshot(row))

    def put_blob(self, claims, kind, raw, sha256, idempotency_key):
        if kind not in {"model_payload","tool_result","artifact"} or hashlib.sha256(raw).hexdigest() != sha256:
            raise GatewayError("OBJECT_INTEGRITY",422)
        with transaction_scope() as conn:
            self.guard(conn,claims)
            limit = self.snapshot(self._get(conn,claims,claims["limits_ref"]))["body"]["max_blob_bytes"]
            if len(raw)>min(limit,self.max_blob_bytes):
                raise GatewayError("BLOB_TOO_LARGE",413)
            row=self._put(conn,int(claims["user_id"]),int(claims["bot_id"]),int(claims["run_id"]),kind,raw,key=scoped_action_id(claims,idempotency_key))
            conn.execute("INSERT OR IGNORE INTO invstbot_gateway_grant(execution_id,object_id,created_at) VALUES(?,?,?)", (claims["execution_id"],row["object_id"],timestamp()))
            return self.blob_ref(row)

    def issue_permit(self, claims, request, key):
        validate("PermitRequest",request)
        if digest(request["call"]) != request["request_sha256"]:
            raise GatewayError("IDEMPOTENCY_CONFLICT")
        with transaction_scope() as conn:
            self.guard(conn,claims)
            row=conn.execute("SELECT * FROM invstbot_gateway_permit WHERE execution_id=? AND request_key=?",(claims["execution_id"],key)).fetchone()
            bodyhash=digest(request)
            if row:
                if row["body_hash"]!=bodyhash: raise GatewayError("IDEMPOTENCY_CONFLICT")
                if row["expires_epoch"]<=self.clock(): raise GatewayError("PERMIT_EXPIRED")
                return decode(row["response_json"])
            limits=self.snapshot(self._get(conn,claims,claims["limits_ref"]))["body"]
            quota=4*(limits["api_attempts"]+limits["tool_calls"])
            count=conn.execute("SELECT COUNT(*) AS n FROM invstbot_gateway_permit WHERE execution_id=?",(claims["execution_id"],)).fetchone()["n"]
            if count>=quota:raise GatewayError("PERMIT_QUOTA",429)
            response={"permit_id":"permit_"+uuid.uuid4().hex,"nonce":secrets.token_urlsafe(32),"expires_at":timestamp_from_epoch(self.clock()+30),"request_sha256":request["request_sha256"]}
            conn.execute("INSERT INTO invstbot_gateway_permit(permit_id,execution_id,run_id,fencing_token,kind,action_id,request_hash,body_hash,nonce_hash,expires_epoch,request_key,response_json,status) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (response["permit_id"],claims["execution_id"],int(claims["run_id"]),claims["fencing_token"],request["kind"],request["call"].get("action_id") or request["call"]["model_call_id"],request["request_sha256"],bodyhash,hashlib.sha256(response["nonce"].encode()).hexdigest(),self.clock()+30,key,canonical(response).decode(),"issued"))
            return validate("Permit",response)

    def accept_call(self, claims, kind, call, instance_id):
        descriptor={k:v for k,v in call.items() if k not in {"permit_id","nonce"}}
        action=scoped_action_id(claims,call.get("action_id") or call["model_call_id"])
        call_key=kind+":"+str(claims["run_id"])+":"+action
        with transaction_scope() as conn:
            self.guard(conn,claims)
            row=conn.execute("SELECT * FROM invstbot_gateway_call WHERE call_key=?",(call_key,)).fetchone()
            if row:
                if row["request_hash"]!=digest(descriptor) or row["execution_id"]!=claims["execution_id"]: raise GatewayError("IDEMPOTENCY_CONFLICT")
                return dict(row),False
            if kind=="tool":
                from .microapp_tools import guard_micro_tool
                guard_micro_tool(conn,claims,call)
                capabilities=self.snapshot(self._get(conn,claims,claims["capabilities_ref"]))["body"]
                limits=self.snapshot(self._get(conn,claims,claims["limits_ref"]))["body"]
                spec=next((t for t in capabilities["tools"] if t["name"]==call["tool"]),None)
                active=conn.execute("SELECT descriptor_json,execution_id FROM invstbot_gateway_call WHERE run_id=? AND kind='tool' AND status IN ('accepted','running','recovering')",(int(claims["run_id"]),)).fetchall()
                if claims.get("child_id"):
                    # Local envelope is additional to, never a replacement for,
                    # the root's total and parallel-read envelope.
                    count=conn.execute("SELECT COUNT(*) AS n FROM invstbot_gateway_call WHERE run_id=? AND execution_id=? AND kind='tool'",(int(claims["run_id"]),claims["execution_id"])).fetchone()["n"]
                    if count>=limits["tool_calls"] or sum(r["execution_id"]==claims["execution_id"] for r in active)>=limits["parallel_reads"]:
                        raise GatewayError("CHILD_BUDGET_EXHAUSTED",429)
                    limits=self.root_limits(claims)
                    parent=self.execution(conn,claims["parent_execution_id"])
                    capabilities=self.snapshot(self._get(conn,{**claims,"execution_id":parent["execution_id"]},parent["capabilities_ref"]))["body"]
                active_names=[decode(r["descriptor_json"])["tool"] for r in active]
                allowed={t["name"]:t for t in capabilities["tools"]}
                # Unknown/recovering effects keep their slot. Writes and tools
                # without a parallel-safety declaration serialize the root.
                parallel=spec and spec["read_only"] and spec["parallel_safe"]
                if active and (not parallel or any(not allowed.get(n,{}).get("parallel_safe",False) or not allowed.get(n,{}).get("read_only",False) for n in active_names)):
                    raise GatewayError("CONCURRENCY_LIMIT",429)
                if len(active)>=limits["parallel_reads"]:raise GatewayError("CONCURRENCY_LIMIT",429)
            permit=conn.execute("SELECT * FROM invstbot_gateway_permit WHERE permit_id=?",(call["permit_id"],)).fetchone()
            if (not permit or permit["execution_id"]!=claims["execution_id"] or permit["kind"]!=kind or permit["status"]!="issued"
                    or permit["expires_epoch"]<=self.clock() or permit["request_hash"]!=digest(descriptor)
                    or permit["nonce_hash"]!=hashlib.sha256(call["nonce"].encode()).hexdigest()):
                raise GatewayError("CAPABILITY_DENIED",403)
            conn.execute("UPDATE invstbot_gateway_permit SET status='consumed' WHERE permit_id=?",(call["permit_id"],))
            now=timestamp()
            conn.execute("INSERT INTO invstbot_gateway_call(call_key,kind,action_id,user_id,bot_id,run_id,execution_id,fencing_token,request_hash,descriptor_json,status,receipt_json,context_json,worker_owner,lease_epoch,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (call_key,kind,action,int(claims["user_id"]),int(claims["bot_id"]),int(claims["run_id"]),claims["execution_id"],claims["fencing_token"],digest(descriptor),canonical(descriptor).decode(),"accepted",None,"{}",instance_id,self.clock()+30,now,now))
            return dict(conn.execute("SELECT * FROM invstbot_gateway_call WHERE call_key=?",(call_key,)).fetchone()),True

    def call(self, action_id, kind, *, claims=None):
        with get_conn() as conn:
            if claims:
                row=conn.execute("SELECT * FROM invstbot_gateway_call WHERE kind=? AND action_id=? AND user_id=? AND bot_id=? AND run_id=?",(kind,scoped_action_id(claims,action_id),int(claims["user_id"]),int(claims["bot_id"]),int(claims["run_id"]))).fetchone()
                if row and row["execution_id"]!=claims["execution_id"]:row=None
            else:
                rows=conn.execute("SELECT * FROM invstbot_gateway_call WHERE kind=? AND action_id=? LIMIT 2",(kind,action_id)).fetchall()
                row=rows[0] if len(rows)==1 else None
            if row is None: raise GatewayError("CALL_NOT_FOUND",404)
            result=dict(row)
        return self.sync_approval(result) if kind=="tool" and result["status"]=="approval_required" else result

    def sync_approval(self,row):
        """Project the platform's already-executed decision; never call a tool.

        The original action/run/owner/arguments must match. Pending or claimed
        approvals remain parked, and historical execution closure does not make
        accounting/audit results unreadable.
        """
        from app.mybot_turn_store import _owned
        from app.invstbot_approvals import canonical_arguments,_decided_output
        with transaction_scope() as conn:
            _owned(conn,row["user_id"],row["bot_id"],row["run_id"],locking=True)
            suffix=" FOR UPDATE" if _is_mysql_conn(conn) else ""
            current=conn.execute("SELECT * FROM invstbot_gateway_call WHERE call_key=?"+suffix,(row["call_key"],)).fetchone()
            if not current or current["status"]!="approval_required":return dict(current or row)
            receipt=decode(current["receipt_json"]);call=decode(current["descriptor_json"])
            approved=conn.execute("SELECT * FROM invstbot_tool_approval WHERE id=? AND user_id=? AND bot_id=? AND run_id=?",(int(receipt["approval_id"]),row["user_id"],row["bot_id"],row["run_id"])).fetchone()
            if not approved:raise GatewayError("APPROVAL_INTEGRITY")
            approved=dict(approved)
            if approved["tool"]!=call["tool"] or approved["arguments_hash"]!=canonical_arguments(call["arguments"])[2]:
                raise GatewayError("APPROVAL_INTEGRITY")
            status=approved["status"]
            if status not in {"executed","failed","rejected","expired"}:return dict(current)
            text=_decided_output(approved)
            try:value=decode(text)
            except GatewayError:value={"text":text}
            blob=self.publish_blob(row["user_id"],row["bot_id"],row["run_id"],"tool_result",text.encode(),key="approval:"+str(approved["id"]))
            self.grant_ref(row["execution_id"],blob["object_id"],"blob")
            final_status="succeeded" if status=="executed" else "failed" if status=="failed" else "rejected"
            receipt.update(status=final_status,executed=status in {"executed","failed"},receipt_ref=blob["object_id"],
                result=value if len(canonical(value))<=32000 else {"text":text[:8000],"truncated":True,"object_ref":blob},
                error_code=None if final_status=="succeeded" else "APPROVAL_"+status.upper())
            validate("ToolReceipt",receipt)
            conn.execute("UPDATE invstbot_gateway_call SET status=?,receipt_json=?,updated_at=? WHERE call_key=? AND status='approval_required'",(final_status,canonical(receipt).decode(),timestamp(),row["call_key"]))
            return dict(conn.execute("SELECT * FROM invstbot_gateway_call WHERE call_key=?",(row["call_key"],)).fetchone())

    def update_call(self, call_key, status, receipt=None, context=None):
        with transaction_scope() as conn:
            row=conn.execute("SELECT * FROM invstbot_gateway_call WHERE call_key=?"+(" FOR UPDATE" if _is_mysql_conn(conn) else ""),(call_key,)).fetchone()
            if not row or row["status"] in {"succeeded","failed","uncertain","approval_required","rejected"}:
                if row and receipt and row["receipt_json"]==canonical(receipt).decode(): return
                raise GatewayError("CALL_ALREADY_CLOSED")
            conn.execute("UPDATE invstbot_gateway_call SET status=?,receipt_json=?,context_json=?,updated_at=? WHERE call_key=?",
                (status,canonical(receipt).decode() if receipt else None,canonical(context).decode() if context is not None else row["context_json"],timestamp(),call_key))

    def append_stream(self, call_key, event):
        validate("ModelStreamEvent",event)
        raw=canonical(event).decode()
        if len(raw.encode())>65536: raise GatewayError("EVENT_TOO_LARGE",413)
        with transaction_scope() as conn:
            row=conn.execute("SELECT status FROM invstbot_gateway_call WHERE call_key=?"+(" FOR UPDATE" if _is_mysql_conn(conn) else ""),(call_key,)).fetchone()
            if not row: raise GatewayError("CALL_NOT_FOUND",404)
            if row["status"] not in {"accepted","running"} and not (row["status"]=="recovering" and event["type"]=="model.failed"): raise GatewayError("CALL_ALREADY_CLOSED")
            last=conn.execute("SELECT COALESCE(MAX(seq),0) AS n FROM invstbot_gateway_stream WHERE call_key=?",(call_key,)).fetchone()["n"]
            if event["stream_seq"]!=last+1: raise GatewayError("EVENT_INTEGRITY")
            conn.execute("INSERT INTO invstbot_gateway_stream(call_key,seq,payload_json,created_at) VALUES(?,?,?,?)",(call_key,event["stream_seq"],raw,timestamp()))

    def stream_events(self, call_key, after):
        with get_conn() as conn:
            # Retired contexts are canonical JSON with this reserved key first.
            # Read only its fixed prefix; SSE polling must never reload/parse a
            # potentially large accumulated tool context on every heartbeat.
            row=conn.execute("SELECT status,SUBSTR(context_json,1,32) AS context_prefix FROM invstbot_gateway_call WHERE call_key=?",(call_key,)).fetchone()
            if row and row['context_prefix'].startswith('{"_body_retired_v1":true'):raise GatewayError('OBJECT_RETIRED',410)
            rows=conn.execute("SELECT payload_json FROM invstbot_gateway_stream WHERE call_key=? AND seq>? ORDER BY seq LIMIT 100",(call_key,after)).fetchall()
            return [decode(r["payload_json"]) for r in rows],row["status"]

    def last_stream_seq(self,call_key):
        with get_conn() as conn:
            return conn.execute("SELECT COALESCE(MAX(seq),0) AS n FROM invstbot_gateway_stream WHERE call_key=?",(call_key,)).fetchone()["n"]

    def heartbeat_call(self, call_key, instance_id):
        with transaction_scope() as conn:
            updated=conn.execute("UPDATE invstbot_gateway_call SET lease_epoch=?,updated_at=? WHERE call_key=? AND worker_owner=? AND status IN ('accepted','running')",(self.clock()+30,timestamp(),call_key,instance_id))
            if updated.rowcount!=1: raise GatewayError("CALL_ALREADY_CLOSED")

    def read_tool_receipt_by_ref(self, user_id, bot_id, run_id, receipt_ref):
        from app.mybot_turn_store import _owned
        with get_conn() as conn:
            _owned(conn,int(user_id),int(bot_id),int(run_id))
            rows=conn.execute("SELECT receipt_json FROM invstbot_gateway_call WHERE kind='tool' AND user_id=? AND bot_id=? AND run_id=? AND receipt_json IS NOT NULL LIMIT 192",(user_id,bot_id,run_id)).fetchall()
            for row in rows:
                receipt=decode(row["receipt_json"])
                if receipt["receipt_ref"]==receipt_ref: return receipt
        raise GatewayError("OBJECT_NOT_FOUND",404)

    @staticmethod
    def context_delta(before,after):
        """Store only this real call's new facts, not N cumulative ledgers.

        Re-reading 192 ever-growing context snapshots is quadratic and was a
        source of memory/JSON pressure in the old execution hot path.
        """
        result={}
        for key,value in after.items():
            old=before.get(key)
            if value==old:continue
            value=copy.deepcopy(value)
            if key=="_mybot_research_evidence_state":
                old=old or {};known={r["id"] for r in old.get("records",[])}
                value["records"]=[r for r in value.get("records",[]) if r["id"] not in known]
                value["stored_bytes"]=sum(len(r["result"].encode())+len(r["arguments"].encode()) for r in value["records"])
                value["dropped_observations"]=max(0,value.get("dropped_observations",0)-old.get("dropped_observations",0))
                value["issues"]=[item for item in value.get("issues",[]) if item not in old.get("issues",[])]
            elif key=="_research_models":
                known={(str(r.get("spec",{}).get("model_id")),str(r.get("spec",{}).get("version"))) for r in old or []}
                value=[r for r in value if (str(r.get("spec",{}).get("model_id")),str(r.get("spec",{}).get("version"))) not in known]
            result[key]=value
        return result

    def attachment_observations(self,claims):
        """Owned typed full text, explicitly selected in an accepted child result.

        This is a platform attachment observation, never a synthetic tool call
        or ToolReceipt. Image-only inputs, binary originals, directory metadata,
        unselected refs and incomplete extraction cannot enter this collection.
        """
        if claims.get("child_id"):return []
        from invstbot_api.harness.children import _missing
        from app.agent_summary import _tool_result_empty,_tool_result_failed
        from app.text_quality import text_quality_issue
        from app.research_evidence import MAX_OBSERVATION_BYTES
        with get_conn() as conn:
            try:
                rows=conn.execute("SELECT execution_id,input_ref,result_json FROM invstbot_harness_child WHERE parent_execution_id=? AND parent_fencing_token=? AND goal_revision=? AND plan_version=? AND joined_at IS NOT NULL AND candidate_live=1 AND status='closed'",(claims["execution_id"],claims["fencing_token"],claims["goal_revision"],claims["plan_version"])).fetchall()
            except Exception as exc:
                if _missing(exc):return []
                raise
            if not rows:return []
            sources={row["execution_id"]:self.snapshot(self._get(conn,{**claims,"execution_id":row["execution_id"]},row["input_ref"]))["body"] for row in rows}
            if not any(a["kind"] in {"text","pdf"} and a["content_ref"] and not a["truncated"] for value in sources.values() for a in value["attachment_refs"]):return []
            create=conn.execute("SELECT payload_json FROM invstbot_engine_delivery WHERE execution_id=? AND kind='create' LIMIT 1",(claims["execution_id"],)).fetchone()
            if not create:return []
            parent_ref=decode(create["payload_json"])["input_ref"]
            parent=self.snapshot(self._get(conn,claims,parent_ref))["body"]
            typed={a["content_ref"]["object_id"]:a for a in parent["attachment_refs"] if a["kind"] in {"text","pdf"} and a["content_ref"] and not a["truncated"]}
            found={}
            for row in rows:
                result=decode(row["result_json"])
                if result["acceptance"] not in {"accepted","partial"}:continue
                child_claims={**claims,"execution_id":row["execution_id"]}
                source=sources[row["execution_id"]]
                for item in source["attachment_refs"]:
                    ref=item["content_ref"]
                    if item["kind"] not in {"text","pdf"} or item["truncated"] or not ref or ref["object_id"] not in result["evidence_refs"]:continue
                    original=typed.get(ref["object_id"])
                    if not original or original["source_id"]!=item["source_id"] or original["content_ref"]!=ref:continue
                    blob=self._get(conn,claims,ref["object_id"])
                    self._get(conn,child_claims,ref["object_id"])
                    if blob["kind"]!="artifact" or self.blob_ref(blob)!=ref:continue
                    raw=self.raw(blob)
                    try:text=raw.decode("utf-8",errors="strict")
                    except UnicodeError:continue
                    args=canonical({"source_id":original["source_id"],"name":original["name"],"mime":original["mime"],"content_ref":ref}).decode()
                    if not text.strip() or len(raw)+len(args.encode())>MAX_OBSERVATION_BYTES or text_quality_issue(text) or _tool_result_empty(text) or _tool_result_failed(text):continue
                    found[ref["object_id"]]={"id":ref["object_id"],"source_kind":"attachment","source_locator":"attachment:"+ref["object_id"],
                        "tool":"platform_attachment","arguments":args,"arguments_hash":hashlib.sha256(args.encode()).hexdigest(),
                        "result":text,"result_hash":hashlib.sha256(raw).hexdigest(),"result_chars":len(text),"retrieved_urls":[]}
            return list(found.values())

    def call_context(self, claims):
        with get_conn() as conn:
            rows=list(conn.execute("SELECT context_json,receipt_json,execution_id FROM invstbot_gateway_call WHERE kind='tool' AND run_id=? AND user_id=? AND bot_id=? AND execution_id=? AND status IN ('succeeded','failed') ORDER BY updated_at,call_key LIMIT 192",
                (int(claims["run_id"]),int(claims["user_id"]),int(claims["bot_id"]),claims["execution_id"])).fetchall())
            accepted={}
            if not claims.get("child_id"):
                from invstbot_api.harness.children import _missing
                try:
                    children=conn.execute("SELECT execution_id,result_json FROM invstbot_harness_child WHERE parent_execution_id=? AND parent_fencing_token=? AND goal_revision=? AND plan_version=? AND joined_at IS NOT NULL AND candidate_live=1 AND status='closed'",(claims["execution_id"],claims["fencing_token"],claims["goal_revision"],claims["plan_version"])).fetchall()
                except Exception as exc:
                    if not _missing(exc):raise
                    children=[]
                for child in children:
                    result=decode(child["result_json"])
                    if result["acceptance"] not in {"accepted","partial"}:continue
                    refs=set(result["evidence_refs"])
                    if not refs:continue
                    accepted[child["execution_id"]]=refs
                    rows.extend(conn.execute("SELECT context_json,receipt_json,execution_id FROM invstbot_gateway_call WHERE kind='tool' AND run_id=? AND execution_id=? AND status='succeeded' ORDER BY updated_at,call_key LIMIT 192",(int(claims["run_id"]),child["execution_id"])).fetchall())
        context={}
        for row in rows:
            value=decode(row["context_json"])
            if row["execution_id"] in accepted:
                refs=accepted[row["execution_id"]]
                state=value.get("_mybot_research_evidence_state")
                clean={}
                if state:
                    state=copy.deepcopy(state);state["records"]=[r for r in state.get("records",[]) if r["id"] in refs]
                    state["stored_bytes"]=sum(len(r["result"].encode())+len(r["arguments"].encode()) for r in state["records"])
                    if state["records"]:clean["_mybot_research_evidence_state"]=state
                receipt=decode(row["receipt_json"]) if row["receipt_json"] else {}
                # Calculation snapshots only cross when their own executed
                # calculation receipt was explicitly accepted by the parent.
                models=value.get("_research_models",[]) if receipt.get("receipt_ref") in refs else []
                if models:clean["_research_models"]=models
                value=clean
            for key,item in value.items():
                if key=="_mybot_research_evidence_state":
                    if key not in context:
                        context[key]=copy.deepcopy(item);continue
                    target=context[key]
                    known={r["id"] for r in target["records"]}
                    target["records"].extend(r for r in item.get("records",[]) if r["id"] not in known)
                    target["stored_bytes"]=sum(len(r["result"].encode())+len(r["arguments"].encode()) for r in target["records"])
                    target["partial"]=bool(target.get("partial") or item.get("partial"))
                    target["dropped_observations"]=target.get("dropped_observations",0)+item.get("dropped_observations",0)
                    target.setdefault("issues",[]).extend(issue for issue in item.get("issues",[]) if issue not in target.get("issues",[]))
                elif key=="_research_models":
                    target=context.setdefault(key,[])
                    known={(str(r.get("spec",{}).get("model_id")),str(r.get("spec",{}).get("version"))) for r in target}
                    target.extend(r for r in item if (str(r.get("spec",{}).get("model_id")),str(r.get("spec",{}).get("version"))) not in known)
                elif key=="_mybot_research_prior_state":
                    target=context.setdefault(key,{})
                    for field,value in item.items():
                        if isinstance(value,list):
                            rows=target.setdefault(field,[])
                            rows.extend(x for x in value if x not in rows)
                        else:target[field]=value
                else: context[key]=item
        attachments=self.attachment_observations(claims)
        if attachments:
            target=context.setdefault("_mybot_research_evidence_state",{"schema_version":1,"owner":{k:int(claims[k]) for k in ("user_id","bot_id","run_id")},"records":[],"stored_bytes":0,"partial":False,"dropped_observations":0,"issues":[]})
            known={r["id"] for r in target["records"]}
            target["records"].extend(r for r in attachments if r["id"] not in known)
        # Preserve complete originals and the existing evidence envelope; no
        # child fan-out can silently turn a bounded ledger into N full copies.
        from app.research_evidence import MAX_TOTAL_BYTES,MAX_RECORDS
        state=context.get("_mybot_research_evidence_state")
        if state:
            kept=[];size=0;dropped=0
            for record in state.get("records",[]):
                count=len(record["result"].encode())+len(record["arguments"].encode())
                if size+count>MAX_TOTAL_BYTES or len(kept)>=MAX_RECORDS:dropped+=1;continue
                kept.append(record);size+=count
            state.update(records=kept,stored_bytes=size)
            if dropped:
                state["partial"]=True;state["dropped_observations"]=state.get("dropped_observations",0)+dropped
                state.setdefault("issues",[]).append({"code":"evidence_capacity_exceeded","dropped_observations":dropped})
        if "_research_models" in context:context["_research_models"]=context["_research_models"][:10]
        return context

    def input_snapshot(self,claims):
        with transaction_scope() as conn:
            self.guard(conn,claims)
            objects=conn.execute("SELECT o.* FROM invstbot_gateway_object o JOIN invstbot_gateway_grant g ON g.object_id=o.object_id WHERE g.execution_id=? AND o.kind='snapshot:input' AND o.run_id=? LIMIT 2",(claims["execution_id"],int(claims["run_id"]))).fetchall()
            if len(objects)!=1:raise GatewayError("INPUT_BINDING_INVALID")
            return self.snapshot(objects[0])

    def claim_expired_calls(self,instance_id,limit=50):
        claimed=[]
        with transaction_scope() as conn:
            suffix=" FOR UPDATE" if _is_mysql_conn(conn) else ""
            rows=conn.execute("SELECT * FROM invstbot_gateway_call WHERE status IN ('accepted','running') AND lease_epoch<=? ORDER BY lease_epoch LIMIT ?"+suffix,(self.clock(),limit)).fetchall()
            for row in rows:
                conn.execute("UPDATE invstbot_gateway_call SET status='recovering',worker_owner=?,lease_epoch=?,updated_at=? WHERE call_key=?",(instance_id,self.clock()+30,timestamp(),row["call_key"]))
                claimed.append(dict(row))
        return claimed

    def historical_execution(self,execution_id):
        with get_conn() as conn:
            row=self.execution(conn,execution_id)
            if row is None:raise GatewayError("OBJECT_NOT_FOUND",404)
            return row

    def ready(self):
        with get_conn() as conn:
            for table,columns in (("invstbot_gateway_object","object_id"),("invstbot_gateway_grant","execution_id"),("invstbot_gateway_permit","permit_id"),("invstbot_gateway_call","call_key"),("invstbot_gateway_stream","seq"),("invstbot_gateway_command","command_id"),("invstbot_gateway_model_price","model_binding_ref"),("invstbot_model_attempt","http_attempt_id,status,held_points"),("invstbot_model_root_hold","run_id,held_points"),("invstbot_harness_binding","execution_id,status,capabilities_ref,policy_ref,limits_ref"),("mybot_turn_state","run_id,budget_json")):
                conn.execute("SELECT "+columns+" FROM "+table+" LIMIT 0")


def timestamp_from_epoch(epoch):
    from datetime import datetime,timezone
    return datetime.fromtimestamp(epoch,timezone.utc).isoformat(timespec="milliseconds").replace("+00:00","Z")
