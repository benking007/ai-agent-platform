"""Private child transport persistence; never publishes a product answer.

The ChildStore owns authorization, slots and proposed results. This repository
only owns durable create/control/ACK delivery, event integrity, checkpoint proof
and the private native answer buffer. It never invokes root finalization and
never treats native usage as provider accounting.
"""
from __future__ import annotations

import json
from datetime import timedelta

from app.db import get_conn,transaction_scope,_is_mysql_conn
from app.time_semantics import format_utc_storage,parse_timestamp,utc_now
from invstbot_api.agent_gateway.ledger import _transaction_retry

from .contracts import canonical_bytes,digest,validate


class ChildRuntimeConflict(ValueError):
    def __init__(self,code):
        self.code=code
        super().__init__(code)


def child_runtime_schema(mysql=False):
    text="LONGTEXT" if mysql else "TEXT"
    binary=" COLLATE utf8mb4_bin" if mysql else ""
    tail=" ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin" if mysql else ""
    keys=", KEY idx_child_delivery_queue(status,next_attempt_at), KEY idx_child_delivery_lease(status,lease_until), KEY idx_child_delivery_execution(execution_id,status)" if mysql else ""
    runtime_key=", KEY idx_child_runtime_active(native_status,execution_id)" if mysql else ""
    sql=f"""
CREATE TABLE IF NOT EXISTS invstbot_child_runtime (
 execution_id VARCHAR(128){binary} PRIMARY KEY, user_id BIGINT NOT NULL, bot_id BIGINT NOT NULL,run_id BIGINT NOT NULL,
 descriptor_json {text} NOT NULL,descriptor_sha256 CHAR(64) NOT NULL,
 event_seq BIGINT NOT NULL DEFAULT 0,event_bytes BIGINT NOT NULL DEFAULT 0,
 checkpoint_json {text} NULL,snapshot_json {text} NULL,
 answer_revision BIGINT NOT NULL DEFAULT 0,answer_text {text} NOT NULL,
 native_status VARCHAR(24) NOT NULL,terminal_json {text} NULL,
 created_at VARCHAR(40) NOT NULL,updated_at VARCHAR(40) NOT NULL{runtime_key}
){tail};
CREATE TABLE IF NOT EXISTS invstbot_child_delivery (
 message_id VARCHAR(128){binary} PRIMARY KEY, execution_id VARCHAR(128){binary} NOT NULL,
 user_id BIGINT NOT NULL,bot_id BIGINT NOT NULL,run_id BIGINT NOT NULL,
 kind VARCHAR(16) NOT NULL,payload_json {text} NOT NULL,payload_sha256 CHAR(64) NOT NULL,
 status VARCHAR(16) NOT NULL,attempts BIGINT NOT NULL DEFAULT 0,next_attempt_at VARCHAR(40) NOT NULL,
 lease_owner VARCHAR(64) NULL,lease_until VARCHAR(40) NULL,error_code VARCHAR(64) NULL,
 created_at VARCHAR(40) NOT NULL,updated_at VARCHAR(40) NOT NULL{keys}
){tail};
CREATE TABLE IF NOT EXISTS invstbot_child_event (
 execution_id VARCHAR(128){binary} NOT NULL,event_seq BIGINT NOT NULL,
 payload_sha256 CHAR(64) NOT NULL,payload_json {text} NOT NULL,accepted_live INTEGER NOT NULL,
 created_at VARCHAR(40) NOT NULL,PRIMARY KEY(execution_id,event_seq)
){tail};
"""
    if not mysql:
        sql+="CREATE INDEX IF NOT EXISTS idx_child_runtime_active ON invstbot_child_runtime(native_status,execution_id);\nCREATE INDEX IF NOT EXISTS idx_child_delivery_queue ON invstbot_child_delivery(status,next_attempt_at);\nCREATE INDEX IF NOT EXISTS idx_child_delivery_lease ON invstbot_child_delivery(status,lease_until);\nCREATE INDEX IF NOT EXISTS idx_child_delivery_execution ON invstbot_child_delivery(execution_id,status);\n"
    return sql


def _suffix(conn):return " FOR UPDATE" if _is_mysql_conn(conn) else ""
def _json(value):return canonical_bytes(value).decode("utf-8")


class ChildRuntimeStore:
    MAX_EVENTS=2048
    MAX_EVENT_BYTES=16*1024*1024
    MAX_ANSWER_BYTES=1024*1024

    def __init__(self,children):
        self.children=children

    @staticmethod
    def _state(conn,eid,*,locking=False):
        row=conn.execute("SELECT * FROM invstbot_child_runtime WHERE execution_id=?"+(_suffix(conn) if locking else ""),(eid,)).fetchone()
        return dict(row) if row else None

    def context(self,eid):
        with get_conn() as conn:
            child=self.children.guard(conn,eid,require_active=False)
            return {"child":dict(child),"runtime":self._state(conn,eid)}

    def prepare(self,conn,child,descriptor):
        validate("ChildExecutionCreate",descriptor)
        for key in ("execution_id","session_id","execution_owner","fencing_token","parent_execution_id","parent_fencing_token","child_id"):
            if str(descriptor[key])!=str(child[key]):raise ChildRuntimeConflict("EVENT_INTEGRITY")
        encoded=_json(descriptor)
        if len(encoded.encode())>1048576:raise ChildRuntimeConflict("SCHEMA_INVALID")
        old=self._state(conn,child["execution_id"],locking=True)
        if old:
            if old["descriptor_sha256"]!=digest(descriptor):raise ChildRuntimeConflict("IDEMPOTENCY_CONFLICT")
            return old
        now=format_utc_storage()
        conn.execute("INSERT INTO invstbot_child_runtime(execution_id,user_id,bot_id,run_id,descriptor_json,descriptor_sha256,answer_text,native_status,created_at,updated_at) VALUES(?,?,?,?,?,?,'','prepared',?,?)",
            (child["execution_id"],child["user_id"],child["bot_id"],child["run_id"],encoded,digest(descriptor),now,now))
        self.enqueue(conn,child,"create",descriptor,"child-create:"+child["execution_id"])
        return self._state(conn,child["execution_id"])

    def enqueue(self,conn,child,kind,payload,message_id):
        if kind not in {"create","control","ack"}:raise ValueError("invalid child delivery kind")
        validate({"create":"ChildExecutionCreate","control":"Control","ack":"Ack"}[kind],payload)
        encoded=_json(payload);sha=digest(payload)
        if len(encoded.encode())>1048576:raise ChildRuntimeConflict("SCHEMA_INVALID")
        old=conn.execute("SELECT * FROM invstbot_child_delivery WHERE message_id=?"+_suffix(conn),(message_id,)).fetchone()
        if old:
            if (old["execution_id"],old["kind"],old["payload_sha256"])!=(child["execution_id"],kind,sha):
                raise ChildRuntimeConflict("IDEMPOTENCY_CONFLICT")
            return dict(old)
        now=format_utc_storage()
        conn.execute("INSERT INTO invstbot_child_delivery(message_id,execution_id,user_id,bot_id,run_id,kind,payload_json,payload_sha256,status,next_attempt_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,'pending',?,?,?)",
            (message_id,child["execution_id"],child["user_id"],child["bot_id"],child["run_id"],kind,encoded,sha,now,now,now))
        return dict(conn.execute("SELECT * FROM invstbot_child_delivery WHERE message_id=?",(message_id,)).fetchone())

    def deliveries(self,limit=32):
        now=format_utc_storage()
        with get_conn() as conn:
            return [dict(row) for row in conn.execute("SELECT message_id FROM invstbot_child_delivery WHERE "
                "(status='pending' AND next_attempt_at<=?) OR (status='sending' AND lease_until<=?) "
                "ORDER BY CASE WHEN kind='control' THEN 0 WHEN kind='ack' THEN 1 ELSE 2 END,created_at,message_id LIMIT ?",
                (now,now,max(1,min(100,int(limit))))).fetchall()]

    def create_pending(self,eid):
        with get_conn() as conn:
            row=conn.execute("SELECT status FROM invstbot_child_delivery WHERE message_id=? AND execution_id=? AND kind='create'",
                ('child-create:'+eid,eid)).fetchone()
            return bool(row and row['status'] in {'pending','sending'})

    @_transaction_retry
    def claim_delivery(self,message_id,owner):
        with transaction_scope() as conn:
            row=conn.execute("SELECT * FROM invstbot_child_delivery WHERE message_id=?"+_suffix(conn),(message_id,)).fetchone()
            if not row or row["status"] not in {"pending","sending"}:return None
            if row["status"]=="sending" and parse_timestamp(row["lease_until"]) and parse_timestamp(row["lease_until"])>utc_now():return None
            conn.execute("UPDATE invstbot_child_delivery SET status='sending',lease_owner=?,lease_until=?,attempts=attempts+1,updated_at=? WHERE message_id=?",
                (owner,format_utc_storage(utc_now()+timedelta(seconds=30)),format_utc_storage(),message_id))
            return dict(conn.execute("SELECT * FROM invstbot_child_delivery WHERE message_id=?",(message_id,)).fetchone())

    @_transaction_retry
    def finish_delivery(self,message_id,owner,*,error_code=None,permanent=False):
        with transaction_scope() as conn:
            row=conn.execute("SELECT * FROM invstbot_child_delivery WHERE message_id=?"+_suffix(conn),(message_id,)).fetchone()
            if not row or row["status"]!="sending" or row["lease_owner"]!=owner:return False
            status="dead" if permanent else "pending" if error_code else "acked"
            delay=min(30,2**min(5,int(row["attempts"]))) if error_code else 0
            conn.execute("UPDATE invstbot_child_delivery SET status=?,lease_owner=NULL,lease_until=NULL,error_code=?,next_attempt_at=?,updated_at=? WHERE message_id=?",
                (status,error_code,format_utc_storage(utc_now()+timedelta(seconds=delay)),format_utc_storage(),message_id))
            return True

    def ack(self,conn,child,seq):
        self.enqueue(conn,child,"ack",{"execution_id":child["execution_id"],"acked_seq":int(seq)},f"child-ack:{child['execution_id']}:{int(seq)}")

    @staticmethod
    def _verify_identity(descriptor,value):
        for key in ("execution_id","run_id","fencing_token","plan_version"):
            if str(descriptor[key])!=str(value[key]):raise ChildRuntimeConflict("EVENT_INTEGRITY")
        for key in ("session_id","execution_owner"):
            if key in value and descriptor[key]!=value[key]:raise ChildRuntimeConflict("EVENT_INTEGRITY")

    @staticmethod
    def _checkpoint(old,incoming):
        if old and (int(incoming["session_revision"])<int(old["session_revision"])
                    or (incoming["session_revision"]==old["session_revision"] and incoming!=old)):
            raise ChildRuntimeConflict("EVENT_INTEGRITY")
        return incoming

    @_transaction_retry
    def apply_event(self,event,*,live,terminal):
        """live/terminal are trusted SQL callbacks, never supplied by a runtime."""
        validate("HarnessEvent",event)
        eid,seq=event["execution_id"],int(event["event_seq"])
        with transaction_scope() as conn:
            child=self.children.guard(conn,eid,require_active=False)
            state=self._state(conn,eid,locking=True)
            if not state:raise ChildRuntimeConflict("CAPABILITY_DENIED")
            self._verify_identity(json.loads(state["descriptor_json"]),event)
            sha=digest(event)
            old=conn.execute("SELECT payload_sha256 FROM invstbot_child_event WHERE execution_id=? AND event_seq=?",(eid,seq)).fetchone()
            if old:
                if old["payload_sha256"]!=sha:raise ChildRuntimeConflict("EVENT_INTEGRITY")
                self.ack(conn,child,state["event_seq"])
                return {"acked_seq":state["event_seq"],"duplicate":True}
            if state["native_status"]=="closed":raise ChildRuntimeConflict("EVENT_INTEGRITY")
            if seq!=int(state["event_seq"])+1:raise ChildRuntimeConflict("EVENT_GAP")
            encoded=_json(event);size=len(encoded.encode())
            if size>65536 or seq>self.MAX_EVENTS or size+int(state["event_bytes"])>self.MAX_EVENT_BYTES:
                raise ChildRuntimeConflict("EVENT_INTEGRITY")
            active=bool(live(conn,child))
            conn.execute("INSERT INTO invstbot_child_event(execution_id,event_seq,payload_sha256,payload_json,accepted_live,created_at) VALUES(?,?,?,?,?,?)",
                (eid,seq,sha,encoded,int(active),format_utc_storage()))
            kind,data=event["type"],event["data"]
            if kind=="answer.reset":
                if data["answer_revision"]<=state["answer_revision"]:raise ChildRuntimeConflict("EVENT_INTEGRITY")
                state.update(answer_revision=data["answer_revision"],answer_text="")
            elif kind=="answer.delta":
                if state["answer_revision"]==0:state["answer_revision"]=data["answer_revision"]
                if data["answer_revision"]!=state["answer_revision"] or data["offset"]!=len(state["answer_text"]):raise ChildRuntimeConflict("EVENT_INTEGRITY")
                state["answer_text"]+=data["text"]
                if len(state["answer_text"].encode())>self.MAX_ANSWER_BYTES:raise ChildRuntimeConflict("EVENT_INTEGRITY")
            elif kind=="checkpoint.committed":
                proof={key:data[key] for key in ("checkpoint_id","session_revision","sha256")}
                state["checkpoint_json"]=_json(self._checkpoint(json.loads(state["checkpoint_json"]) if state["checkpoint_json"] else None,proof))
            elif kind=="execution.started":
                state["native_status"]="running"
                if active:self.children.mark_running(conn,eid)
            elif kind=="execution.closed":
                if state["terminal_json"] and state["terminal_json"]!=_json(data):raise ChildRuntimeConflict("EVENT_INTEGRITY")
                terminal(conn,child,data,active)
                state.update(native_status="closed",terminal_json=_json(data))
            conn.execute("UPDATE invstbot_child_runtime SET event_seq=?,event_bytes=?,checkpoint_json=?,answer_revision=?,answer_text=?,native_status=?,terminal_json=?,updated_at=? WHERE execution_id=?",
                (seq,int(state["event_bytes"])+size,state["checkpoint_json"],state["answer_revision"],state["answer_text"],state["native_status"],state["terminal_json"],format_utc_storage(),eid))
            self.ack(conn,child,seq)
            return {"acked_seq":seq,"duplicate":False,"active":active,"closed":kind=="execution.closed"}

    @_transaction_retry
    def apply_snapshot(self,snapshot,*,live,terminal):
        validate("ExecutionSnapshot",snapshot)
        if digest({key:value for key,value in snapshot.items() if key!="snapshot_sha256"})!=snapshot["snapshot_sha256"]:
            raise ChildRuntimeConflict("EVENT_INTEGRITY")
        eid=snapshot["execution_id"]
        with transaction_scope() as conn:
            child=self.children.guard(conn,eid,require_active=False)
            state=self._state(conn,eid,locking=True)
            if not state:raise ChildRuntimeConflict("CAPABILITY_DENIED")
            self._verify_identity(json.loads(state["descriptor_json"]),snapshot)
            through=int(snapshot["snapshot_through_seq"])
            if through<int(state["event_seq"]) or through>int(snapshot["last_event_seq"]):raise ChildRuntimeConflict("EVENT_INTEGRITY")
            encoded=_json(snapshot)
            if state["terminal_json"] and snapshot["status"]!="closed":raise ChildRuntimeConflict("EVENT_INTEGRITY")
            if len(encoded.encode())>2*1024*1024 or len(snapshot["answer_text"].encode())>self.MAX_ANSWER_BYTES:
                raise ChildRuntimeConflict("EVENT_INTEGRITY")
            checkpoint=snapshot["checkpoint"]
            if checkpoint:self._checkpoint(json.loads(state["checkpoint_json"]) if state["checkpoint_json"] else None,checkpoint)
            active=bool(live(conn,child))
            if active and snapshot["status"]=="running":self.children.mark_running(conn,eid)
            candidate={"outcome":snapshot["outcome"],"candidate":snapshot["terminal_candidate"],"stop_reason":snapshot["stop_reason"]}
            if snapshot["status"]=="closed" and not state["terminal_json"]:
                terminal(conn,child,candidate,active)
            elif snapshot["status"]=="closed" and json.loads(state["terminal_json"])!=candidate:
                # Event terminals carry diagnostic keys as well. Compare the
                # accepted business proposal, never overwrite an older result.
                prior=json.loads(state["terminal_json"])
                if any(prior.get(key)!=value for key,value in candidate.items()):raise ChildRuntimeConflict("EVENT_INTEGRITY")
            conn.execute("UPDATE invstbot_child_runtime SET event_seq=?,checkpoint_json=?,snapshot_json=?,answer_revision=?,answer_text=?,native_status=?,terminal_json=?,updated_at=? WHERE execution_id=?",
                (through,_json(checkpoint) if checkpoint else state["checkpoint_json"],encoded,snapshot["answer_revision"],snapshot["answer_text"],snapshot["status"],
                 state["terminal_json"] or (_json(candidate) if snapshot["status"]=="closed" else None),format_utc_storage(),eid))
            self.ack(conn,child,through)
            return {"acked_seq":through,"active":active,"closed":snapshot["status"]=="closed"}
