"""Durable control delivery, runtime inbox and product stream projection.

SQL is synchronous and must run off the API event loop. No startup DDL, model
calls, signing keys or network operations are performed in a transaction.
"""
from __future__ import annotations

import json
import uuid
from datetime import timedelta

from app.db import get_conn, transaction_scope, _is_mysql_conn
from app.mybot_harness_binding import get_execution_binding, get_run_binding
from app.mybot_turn_store import _owned, _state, _guard, _release, _event
from app.time_semantics import format_utc_storage, utc_now, parse_timestamp

from .contracts import canonical_bytes, digest, validate, utc_millis


class EngineConflict(ValueError):
    def __init__(self, code):
        self.code = code
        super().__init__(code)


def _private_microapp(conn,run_id):
    import sqlite3
    try:row=conn.execute('SELECT origin FROM mybot_run WHERE id=?',(int(run_id),)).fetchone()
    except sqlite3.OperationalError as exc:
        if (exc.args and exc.args[0]==1054) or 'no such column: origin' in str(exc).lower():return False
        raise
    return bool(row and row['origin']=='microapp_build')


def engine_schema(mysql=False):
    text = "LONGTEXT" if mysql else "TEXT"
    collate = " COLLATE utf8mb4_bin" if mysql else ""
    tail = " ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_bin" if mysql else ""
    queue_indexes = ", KEY idx_engine_delivery_queue(status,next_attempt_at), KEY idx_engine_delivery_lease(status,lease_until)" if mysql else ""
    sql = f"""
CREATE TABLE IF NOT EXISTS invstbot_engine_session (
 session_id VARCHAR(128){collate} PRIMARY KEY, user_id BIGINT NOT NULL, bot_id BIGINT NOT NULL,
 generation_key CHAR(64) NOT NULL, runtime_pin VARCHAR(128) NOT NULL,
 instance_id VARCHAR(128) NOT NULL, session_revision BIGINT NOT NULL DEFAULT 0,
 checkpoint_json {text} NULL, writer_execution_id VARCHAR(128) NULL,
 successor_generation_key CHAR(64) NULL, quarantine_execution_id VARCHAR(128) NULL,
 updated_at VARCHAR(40) NOT NULL, UNIQUE(user_id,bot_id,generation_key)
){tail};
CREATE TABLE IF NOT EXISTS invstbot_engine_delivery (
 message_id VARCHAR(128){collate} PRIMARY KEY, run_id BIGINT NOT NULL, user_id BIGINT NOT NULL,
 bot_id BIGINT NOT NULL, execution_id VARCHAR(128){collate} NOT NULL,
 kind VARCHAR(32) NOT NULL, payload_json {text} NOT NULL, payload_sha256 CHAR(64) NOT NULL,
 status VARCHAR(24) NOT NULL, attempts INTEGER NOT NULL DEFAULT 0, next_attempt_at VARCHAR(40) NOT NULL,
 lease_owner VARCHAR(64) NULL, lease_until VARCHAR(40) NULL, last_error_code VARCHAR(64) NULL,
 created_at VARCHAR(40) NOT NULL, updated_at VARCHAR(40) NOT NULL{queue_indexes}
){tail};
CREATE TABLE IF NOT EXISTS invstbot_engine_event (
 execution_id VARCHAR(128){collate} NOT NULL, event_seq BIGINT NOT NULL,
 run_id BIGINT NOT NULL, payload_sha256 CHAR(64) NOT NULL, payload_json {text} NOT NULL,
 projected INTEGER NOT NULL, created_at VARCHAR(40) NOT NULL,
 PRIMARY KEY(execution_id,event_seq)
){tail};
CREATE TABLE IF NOT EXISTS invstbot_engine_public_head (
 run_id BIGINT PRIMARY KEY, user_id BIGINT NOT NULL, bot_id BIGINT NOT NULL,
 source_execution_id VARCHAR(128) NOT NULL,
 last_seq BIGINT NOT NULL DEFAULT 0, answer_revision BIGINT NOT NULL DEFAULT 0,
 draft_text {text} NOT NULL, published_text {text} NOT NULL,
 closed INTEGER NOT NULL DEFAULT 0, updated_at VARCHAR(40) NOT NULL
){tail};
CREATE TABLE IF NOT EXISTS invstbot_engine_public_event (
 run_id BIGINT NOT NULL, seq BIGINT NOT NULL, payload_json {text} NOT NULL,
 created_at VARCHAR(40) NOT NULL, PRIMARY KEY(run_id,seq)
){tail};
"""
    if not mysql:
        sql+="CREATE INDEX IF NOT EXISTS idx_engine_delivery_queue ON invstbot_engine_delivery(status,next_attempt_at);\nCREATE INDEX IF NOT EXISTS idx_engine_delivery_lease ON invstbot_engine_delivery(status,lease_until);\n"
    return sql


def _suffix(conn):
    return " FOR UPDATE" if _is_mysql_conn(conn) else ""


def _json(value):
    return canonical_bytes(value).decode("utf-8")


class EngineStore:
    def session(self, conn, *, user_id, bot_id, generation_key, runtime_pin, instance_id, new_user_run_id=None):
        # Quarantine revokes the old root, but an unreachable native process
        # cannot prove that its session writer closed. A later user request may
        # create a separate lineage instead of sharing that native state. The
        # persistent pointer keeps all following runs on that same successor.
        origin_generation=generation_key
        def routed(row):
            # Keep the stable model/protocol generation as a bounded routing
            # alias. Retirement proof is immutable in its own table; this
            # pointer may advance without reviving an old native session.
            if generation_key!=origin_generation:
                conn.execute('UPDATE invstbot_engine_session SET successor_generation_key=?,updated_at=? WHERE user_id=? AND bot_id=? AND generation_key=?',
                    (generation_key,format_utc_storage(),user_id,bot_id,origin_generation))
            return dict(row)
        for _ in range(32):
            row = conn.execute("SELECT * FROM invstbot_engine_session WHERE user_id=? AND bot_id=? AND generation_key=?" + _suffix(conn),
                               (user_id, bot_id, generation_key)).fetchone()
            if row:
                if row["runtime_pin"] != runtime_pin or row["instance_id"] != instance_id:
                    raise EngineConflict("SESSION_CONFLICT")
                if row["successor_generation_key"]:
                    generation_key=row["successor_generation_key"];continue
                from invstbot_api.retention import session_retirement
                retirement=session_retirement(conn,row['session_id'],locking=True)
                if retirement and retirement['status'] in {'retiring','retired'}:
                    generation_key=digest({'parent_generation':generation_key,'retirement_control_id':retirement['control_id']})
                    continue
                writer=get_execution_binding(conn,row["quarantine_execution_id"] or row["writer_execution_id"],locking=True) if row["quarantine_execution_id"] or row["writer_execution_id"] else None
                if writer and (row["quarantine_execution_id"] or writer["status"]=="quarantined"):
                    old_root=_state(conn,user_id,bot_id,writer["run_id"],locking=True)
                    revoked=(old_root["phase"] in {"completed","partial","failed","cancelled"}
                             and old_root["execution_owner"]!=writer["execution_owner"]
                             and int(old_root["fencing_token"])>int(writer["fencing_token"]))
                    if new_user_run_id is None or int(new_user_run_id)==int(writer["run_id"]):
                        raise EngineConflict("SESSION_UNAVAILABLE")
                    if not revoked:
                        raise EngineConflict("SESSION_CONFLICT")
                    successor=digest({"parent_generation":generation_key,"quarantined_execution":writer["execution_id"]})
                    conn.execute("UPDATE invstbot_engine_session SET successor_generation_key=?,updated_at=? WHERE session_id=?",
                                 (successor,format_utc_storage(),row["session_id"]))
                    generation_key=successor;continue
                return routed(row)
            sid = "session_" + digest([str(user_id), str(bot_id), generation_key])[:48]
            conn.execute("INSERT INTO invstbot_engine_session(session_id,user_id,bot_id,generation_key,runtime_pin,instance_id,updated_at) VALUES(?,?,?,?,?,?,?)",
                         (sid, user_id, bot_id, generation_key, runtime_pin, instance_id, format_utc_storage()))
            return routed(conn.execute("SELECT * FROM invstbot_engine_session WHERE session_id=?", (sid,)).fetchone())
        raise EngineConflict("SESSION_UNAVAILABLE")

    def enqueue(self, conn, *, user_id, bot_id, run_id, execution_id, kind, payload, message_id):
        if kind not in {"create", "control", "ack"}:
            raise ValueError("unsupported durable engine command")
        validate({"create":"ExecutionCreate","control":"Control","ack":"Ack"}[kind], payload)
        encoded, sha = _json(payload), digest(payload)
        if len(encoded.encode()) > 1048576:
            raise EngineConflict("SCHEMA_INVALID")
        old = conn.execute("SELECT * FROM invstbot_engine_delivery WHERE message_id=?" + _suffix(conn), (message_id,)).fetchone()
        if old:
            if (old["run_id"], old["execution_id"], old["kind"], old["payload_sha256"]) != (run_id, execution_id, kind, sha):
                raise EngineConflict("IDEMPOTENCY_CONFLICT")
            return dict(old)
        now = format_utc_storage()
        conn.execute("INSERT INTO invstbot_engine_delivery(message_id,run_id,user_id,bot_id,execution_id,kind,payload_json,payload_sha256,status,next_attempt_at,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                     (message_id, run_id, user_id, bot_id, execution_id, kind, encoded, sha, "pending", now, now, now))
        return dict(conn.execute("SELECT * FROM invstbot_engine_delivery WHERE message_id=?", (message_id,)).fetchone())

    def claim_delivery(self, message_id, owner):
        with transaction_scope() as conn:
            row = conn.execute("SELECT * FROM invstbot_engine_delivery WHERE message_id=?" + _suffix(conn), (message_id,)).fetchone()
            if not row or row["status"] not in {"pending", "sending"}:
                return None
            lease = parse_timestamp(row["lease_until"])
            if row["status"] == "sending" and lease and lease > utc_now():
                return None
            conn.execute("UPDATE invstbot_engine_delivery SET status='sending',lease_owner=?,lease_until=?,attempts=attempts+1,updated_at=? WHERE message_id=?",
                         (owner, format_utc_storage(utc_now() + timedelta(seconds=30)), format_utc_storage(), message_id))
            return dict(conn.execute("SELECT * FROM invstbot_engine_delivery WHERE message_id=?", (message_id,)).fetchone())

    def deliveries(self, limit=50):
        with get_conn() as conn:
            now = format_utc_storage()
            return [dict(r) for r in conn.execute(
                "SELECT message_id FROM invstbot_engine_delivery WHERE (status='pending' AND next_attempt_at<=?) OR (status='sending' AND lease_until<=?) ORDER BY CASE WHEN kind='control' THEN 0 WHEN kind='ack' THEN 1 ELSE 2 END,created_at,message_id LIMIT ?",
                (now, now, max(1, min(200, int(limit))))).fetchall()]

    def finish_delivery(self, message_id, owner, *, error_code=None, permanent=False):
        with transaction_scope() as conn:
            row = conn.execute("SELECT * FROM invstbot_engine_delivery WHERE message_id=?" + _suffix(conn), (message_id,)).fetchone()
            if row is None or row["lease_owner"] != owner or row["status"] != "sending":
                return False
            status = "dead" if permanent else "pending" if error_code else "acked"
            delay = min(30, 2 ** min(5, int(row["attempts"]))) if error_code else 0
            conn.execute("UPDATE invstbot_engine_delivery SET status=?,lease_owner=NULL,lease_until=NULL,last_error_code=?,next_attempt_at=?,updated_at=? WHERE message_id=?",
                         (status, error_code, format_utc_storage(utc_now() + timedelta(seconds=delay)), format_utc_storage(), message_id))
            return True

    def agim_candidates(self, limit=20):
        with get_conn() as conn:
            return [dict(r) for r in conn.execute("""
SELECT t.user_id,t.bot_id,t.run_id FROM mybot_turn_state t
JOIN invstbot_harness_run p ON p.run_id=t.run_id AND p.user_id=t.user_id AND p.bot_id=t.bot_id
JOIN mybot_run r ON r.id=t.run_id AND r.user_id=t.user_id AND r.bot_id=t.bot_id
WHERE HEX(p.runtime_backend)='6167696D' AND t.phase='queued' AND t.expires_at>? AND r.status IN ('queued','running')
AND NOT EXISTS (SELECT 1 FROM invstbot_harness_binding old
 WHERE old.user_id=t.user_id AND old.bot_id=t.bot_id AND old.runtime_backend='agim'
 AND HEX(old.runtime_backend)='6167696D' AND old.status IN ('accepted','running','quiescing'))
ORDER BY t.created_at,t.run_id LIMIT ?
""", (format_utc_storage(),max(1, min(200, int(limit))))).fetchall()]

    def active_bindings(self):
        with get_conn() as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM invstbot_harness_binding WHERE runtime_backend='agim' AND status IN ('accepted','running','quiescing') AND HEX(runtime_backend)='6167696D' ORDER BY run_id,fencing_token").fetchall()]

    def terminal_final_holds(self,limit=100):
        """Waiting executions may close before a later product cancellation."""
        with get_conn() as conn:
            rows=conn.execute("SELECT h.user_id,h.bot_id,h.run_id FROM invstbot_model_root_hold h "
                "JOIN mybot_turn_state t ON t.run_id=h.run_id AND t.user_id=h.user_id AND t.bot_id=h.bot_id "
                "WHERE h.status IN ('held','deficit') AND h.held_points>0 "
                "AND t.phase IN ('completed','partial','failed','cancelled') ORDER BY h.run_id LIMIT ?",
                (max(1,min(100,int(limit))),)).fetchall()
        return [dict(row) for row in rows]

    def control_for_state(self, execution_id):
        with get_conn() as conn:
            binding = get_execution_binding(conn, execution_id)
        if not binding:
            return None
        with transaction_scope() as conn:
            _owned(conn, binding["user_id"], binding["bot_id"], binding["run_id"], locking=True)
            state = _state(conn, binding["user_id"], binding["bot_id"], binding["run_id"], locking=True)
            binding = get_execution_binding(conn, execution_id, locking=True)
            if int(state["fencing_token"]) == int(binding["fencing_token"]) and state["execution_owner"] == binding["execution_owner"]:
                return None
            phase = state["phase"]
            operation = "cancel" if phase in {"cancelled", "failed", "partial", "completed"} else "pause" if phase in {"paused", "waiting_user"} else "steer"
            message_id = f"ctl:{execution_id}:{state['fencing_token']}"
            body = {"control_id": message_id, "run_id": str(binding["run_id"]), "execution_id": execution_id,
                    "operation": operation, "previous_fencing_token": int(binding["fencing_token"]),
                    "committed_fencing_token": int(state["fencing_token"]),
                    "committed_plan_version": int(state["active_plan_version"]), "reason": "platform_control",
                    "committed_at": utc_millis(utc_now())}
            # An existing ID must keep its exact original timestamp and body.
            old = conn.execute("SELECT payload_json FROM invstbot_engine_delivery WHERE message_id=?", (message_id,)).fetchone()
            if old:
                return json.loads(old["payload_json"])
            self.enqueue(conn, user_id=binding["user_id"], bot_id=binding["bot_id"], run_id=binding["run_id"],
                         execution_id=execution_id, kind="control", payload=body, message_id=message_id)
            conn.execute("UPDATE invstbot_harness_binding SET status='quiescing',updated_at=? WHERE execution_id=? AND status IN ('accepted','running')",
                         (format_utc_storage(), execution_id))
            return body

    def execution_context(self, execution_id):
        with get_conn() as conn:
            binding = get_execution_binding(conn, execution_id)
            if not binding:
                return None
            state = _state(conn, binding["user_id"], binding["bot_id"], binding["run_id"])
            session = conn.execute("SELECT * FROM invstbot_engine_session WHERE session_id=?", (binding["session_id"],)).fetchone()
            return {"binding": binding, "state": state, "session": dict(session) if session else None}

    def close_absent_execution(self, execution_id):
        """After an authenticated runtime NOT_FOUND, and only after revocation.

        A network timeout is not proof of absence. Callers must not use this to
        steal an active native session or release uncertain external actions.
        """
        from .authority import resolve_execution
        with transaction_scope() as conn:
            binding = get_execution_binding(conn, execution_id)
            if not binding:
                return False
            _owned(conn, binding["user_id"], binding["bot_id"], binding["run_id"], locking=True)
            grant = resolve_execution(conn, execution_id)
            if grant and grant.active:
                return False
            conn.execute("UPDATE invstbot_harness_binding SET status='closed',updated_at=? WHERE execution_id=?", (format_utc_storage(), execution_id))
            conn.execute("UPDATE invstbot_engine_session SET writer_execution_id=NULL,updated_at=? WHERE writer_execution_id=?", (format_utc_storage(), execution_id))
            return True

    def recover_expired(self):
        recovered = []
        for binding in self.active_bindings():
            uid, bid, rid = binding["user_id"], binding["bot_id"], binding["run_id"]
            with transaction_scope() as conn:
                _owned(conn, uid, bid, rid, locking=True)
                state = _state(conn, uid, bid, rid, locking=True)
                pin = get_run_binding(conn, rid, locking=True)
                if not pin or pin["runtime_backend"] != "agim" or state["phase"] not in {"planning", "running", "finalizing"}:
                    continue
                if int(state["fencing_token"]) != int(binding["fencing_token"]):
                    continue
                lease, expiry = parse_timestamp(state["lease_until"]), parse_timestamp(state["expires_at"])
                if lease and lease > utc_now() and expiry and expiry > utc_now():
                    continue
                final = "failed" if not expiry or expiry <= utc_now() else "queued"
                if final == "failed":
                    self._fail_root_locked(conn,binding,state,"harness_absolute_expiry")
                else:
                    _release(conn,state,"queued")
                    _event(conn,state,"turn.queued",{"reason_code":"harness_lease_lost"})
                recovered.append(rid)
            self.control_for_state(binding["execution_id"])
        # A request can expire while queued, before any remote binding exists
        # (or after its previous writer closed). It must not permanently occupy
        # the candidate LIMIT or remain visually busy without an executor.
        with get_conn() as conn:
            queued=conn.execute("SELECT t.user_id,t.bot_id,t.run_id FROM mybot_turn_state t "
                "JOIN invstbot_harness_run p ON p.run_id=t.run_id AND p.user_id=t.user_id AND p.bot_id=t.bot_id "
                "WHERE t.phase='queued' AND t.expires_at<=? AND p.runtime_backend='agim' "
                "AND HEX(p.runtime_backend)='6167696D' ORDER BY t.expires_at,t.run_id LIMIT 100",(format_utc_storage(),)).fetchall()
        for row in queued:
            with transaction_scope() as conn:
                _owned(conn,row["user_id"],row["bot_id"],row["run_id"],locking=True)
                state=_state(conn,row["user_id"],row["bot_id"],row["run_id"],locking=True)
                expiry=parse_timestamp(state["expires_at"])
                if state["phase"]!="queued" or (expiry and expiry>utc_now()):continue
                prior=conn.execute("SELECT * FROM invstbot_harness_binding WHERE run_id=? ORDER BY fencing_token DESC LIMIT 1",(row["run_id"],)).fetchone()
                binding=dict(prior) if prior else dict(row,execution_id="admission_"+str(row["run_id"]))
                self._fail_root_locked(conn,binding,state,"harness_absolute_expiry")
                recovered.append(row["run_id"])
        return recovered

    @staticmethod
    def _head(conn, binding):
        row = conn.execute("SELECT * FROM invstbot_engine_public_head WHERE run_id=?" + _suffix(conn), (binding["run_id"],)).fetchone()
        if row:
            return dict(row,_private=_private_microapp(conn,binding['run_id']))
        conn.execute("INSERT INTO invstbot_engine_public_head(run_id,user_id,bot_id,source_execution_id,draft_text,published_text,updated_at) VALUES(?,?,?,?,'','',?)",
                     (binding["run_id"], binding["user_id"], binding["bot_id"], binding["execution_id"], format_utc_storage()))
        return dict(conn.execute("SELECT * FROM invstbot_engine_public_head WHERE run_id=?", (binding["run_id"],)).fetchone(),_private=_private_microapp(conn,binding['run_id']))

    @staticmethod
    def _public(conn, head, body):
        if head.get('_private'):return
        head["last_seq"] += 1
        body = dict(body, seq=head["last_seq"])
        conn.execute("INSERT INTO invstbot_engine_public_event(run_id,seq,payload_json,created_at) VALUES(?,?,?,?)",
                     (head["run_id"], head["last_seq"], _json(body), format_utc_storage()))

    def _publish_answer(self, conn, head, *, complete=False):
        if head.get('_private'):return
        from app.mybot_public_delivery import public_run_text
        draft = head["draft_text"]
        # Do not expose an incomplete diagnostic sentence between token chunks.
        cutoff = len(draft) if complete else max(draft.rfind("\n"), draft.rfind("。"), draft.rfind("！"), draft.rfind("？")) + 1
        safe = public_run_text(draft[:cutoff]).text if cutoff else ""
        if safe == head["published_text"]:
            return
        previous = head["published_text"]
        if not safe.startswith(previous):
            self._public(conn, head, {"kind": "answer_reset", "text": ""})
            previous = ""
        suffix = safe[len(previous):]
        for start in range(0, len(suffix), 8192):
            self._public(conn, head, {"kind": "answer_delta", "text": suffix[start:start + 8192]})
        head["published_text"] = safe

    def apply_event(self, event, *, accept_terminal=None):
        """Commit the inbox, business result and public projection before ACK.

        ``accept_terminal`` does SQL-only acceptance in this borrowed transaction.
        Network calls and callback delivery belong after the commit, never here.
        """
        validate("HarnessEvent", event)
        eid, seq = event["execution_id"], event["event_seq"]
        context = self.execution_context(eid)
        if not context:
            raise EngineConflict("CAPABILITY_DENIED")
        identity = context["binding"]
        error = None
        result = None
        with transaction_scope() as conn:
            run = _owned(conn, identity["user_id"], identity["bot_id"], identity["run_id"], locking=True)
            state = _state(conn, identity["user_id"], identity["bot_id"], identity["run_id"], locking=True)
            binding = get_execution_binding(conn, eid, locking=True)
            sha = digest(event)
            old = conn.execute("SELECT payload_sha256 FROM invstbot_engine_event WHERE execution_id=? AND event_seq=?", (eid, seq)).fetchone()
            if old:
                if old["payload_sha256"] != sha:
                    error = "EVENT_INTEGRITY"
                else:
                    self.enqueue_ack(conn,binding,int(binding["event_seq"]))
                    return {"acked_seq": int(binding["event_seq"]), "duplicate": True, "candidate": None}
            elif seq != int(binding["event_seq"]) + 1:
                raise EngineConflict("EVENT_GAP")
            elif event["run_id"] != str(binding["run_id"]) or event["fencing_token"] != binding["fencing_token"]:
                error = "EVENT_INTEGRITY"
            if error:
                self._quarantine_locked(conn,binding,error,state=state)
            else:
                from .authority import resolve_execution
                authority = resolve_execution(conn, eid)
                live = (authority is not None and authority.active
                        and authority.lease_until_epoch > utc_now().timestamp()
                        and state["phase"] in {"planning", "running", "finalizing"}
                        and state["execution_owner"] == binding["execution_owner"] == run["execution_owner"]
                        and int(state["fencing_token"]) == int(binding["fencing_token"])
                        and int(state["active_plan_version"]) == int(event["plan_version"])
                        and run["status"] == "running")
                conn.execute("INSERT INTO invstbot_engine_event(execution_id,event_seq,run_id,payload_sha256,payload_json,projected,created_at) VALUES(?,?,?,?,?,?,?)",
                             (eid, seq, binding["run_id"], sha, _json(event), int(live), format_utc_storage()))
                conn.execute("UPDATE invstbot_harness_binding SET event_seq=?,updated_at=? WHERE execution_id=?", (seq, format_utc_storage(), eid))
                self.enqueue_ack(conn,binding,seq)
                kind, data = event["type"], event["data"]
                head = self._head(conn, binding)
                if live and head["source_execution_id"] != eid:
                    # The legacy reader may have emitted its synthesized
                    # paused/waiting done at last_seq+1. Reserve that position
                    # before the new execution's reset, never reuse its cursor.
                    head["last_seq"] += 1
                    head.update(source_execution_id=eid, answer_revision=0,
                                draft_text="", published_text="", closed=0)
                    self._public(conn, head, {"kind": "answer_reset", "text": ""})
                candidate = None
                if live and kind == "answer.reset":
                    if data["answer_revision"] <= head["answer_revision"]:
                        raise EngineConflict("EVENT_INTEGRITY")
                    head.update(answer_revision=data["answer_revision"], draft_text="", published_text="", closed=0)
                    self._public(conn, head, {"kind": "answer_reset", "text": ""})
                elif live and kind == "answer.delta":
                    if head["answer_revision"] == 0:
                        head["answer_revision"] = data["answer_revision"]
                    if data["answer_revision"] != head["answer_revision"] or data["offset"] != len(head["draft_text"]):
                        raise EngineConflict("EVENT_INTEGRITY")
                    if len((head["draft_text"] + data["text"]).encode()) > 1048576:
                        raise EngineConflict("EVENT_INTEGRITY")
                    head["draft_text"] += data["text"]
                    self._publish_answer(conn, head)
                elif kind == "checkpoint.committed":
                    checkpoint = {"checkpoint_id": data["checkpoint_id"], "session_revision": data["session_revision"], "sha256": data["sha256"]}
                    session = conn.execute("SELECT * FROM invstbot_engine_session WHERE session_id=?" + _suffix(conn), (binding["session_id"],)).fetchone()
                    # A closing old writer may provide its last checkpoint after
                    # pause/cancel. It cannot rewind or overwrite a new writer.
                    if session and session["writer_execution_id"] == eid:
                        old_checkpoint = json.loads(session["checkpoint_json"]) if session["checkpoint_json"] else None
                        if (data["session_revision"] < int(session["session_revision"])
                                or (old_checkpoint and data["session_revision"] == int(session["session_revision"])
                                    and old_checkpoint != checkpoint)):
                            raise EngineConflict("EVENT_INTEGRITY")
                        conn.execute("UPDATE invstbot_engine_session SET checkpoint_json=?,session_revision=?,updated_at=? WHERE session_id=? AND writer_execution_id=?",
                                     (_json(checkpoint), data["session_revision"], format_utc_storage(), binding["session_id"], eid))
                    elif live:
                        raise EngineConflict("SESSION_CONFLICT")
                    conn.execute("UPDATE invstbot_harness_binding SET checkpoint_id=? WHERE execution_id=?", (data["checkpoint_id"], eid))
                elif kind == "execution.started":
                    conn.execute("UPDATE invstbot_harness_binding SET status='running' WHERE execution_id=? AND status='accepted'", (eid,))
                elif kind == "execution.closed":
                    conn.execute("UPDATE invstbot_harness_binding SET status='closed',updated_at=? WHERE execution_id=?", (format_utc_storage(), eid))
                    conn.execute("UPDATE invstbot_engine_session SET writer_execution_id=NULL,updated_at=? WHERE session_id=? AND writer_execution_id=?", (format_utc_storage(), binding["session_id"], eid))
                    if live and data["outcome"] == "candidate":
                        candidate = data["candidate"]
                    if live and accept_terminal is not None:
                        accept_terminal(conn, binding, data)
                        # The callback writes a terminal projection. Do not
                        # overwrite that head with this event's earlier copy.
                        head = self._head(conn, binding)
                self._compact_public(conn, head)
                conn.execute("UPDATE invstbot_engine_public_head SET source_execution_id=?,last_seq=?,answer_revision=?,draft_text=?,published_text=?,closed=?,updated_at=? WHERE run_id=?",
                             (head["source_execution_id"], head["last_seq"], head["answer_revision"], head["draft_text"], head["published_text"], head["closed"], format_utc_storage(), binding["run_id"]))
                result = {"acked_seq": seq, "duplicate": False, "candidate": candidate, "live": live, "type": kind, "data": data}
        if error:
            raise EngineConflict(error)
        return result

    def commit_public_terminal(self, conn, binding, *, answer, status, failure_code=None):
        head = self._head(conn, binding)
        if head.get('_private'):
            conn.execute('UPDATE invstbot_engine_public_head SET closed=1,updated_at=? WHERE run_id=?',(format_utc_storage(),binding['run_id']))
            return
        head["draft_text"] = answer
        self._publish_answer(conn, head, complete=True)
        payload = {"kind": "done", "status": status, "answer": head["published_text"], "error": ""}
        if failure_code:
            payload["failure_code"] = failure_code
        self._public(conn, head, payload)
        self._compact_public(conn, head)
        conn.execute("UPDATE invstbot_engine_public_head SET last_seq=?,draft_text=?,published_text=?,closed=1,updated_at=? WHERE run_id=?",
                     (head["last_seq"], head["draft_text"], head["published_text"], format_utc_storage(), binding["run_id"]))

    def _compact_public(self, conn, head):
        if head.get('_private'):return
        count = conn.execute("SELECT COUNT(*) AS n FROM invstbot_engine_public_event WHERE run_id=?", (head["run_id"],)).fetchone()["n"]
        if count < 1024:
            return
        floor = head["last_seq"] + 1
        self._public(conn, head, {"kind": "answer_reset", "text": ""})
        text = head["published_text"]
        for offset in range(0, len(text), 8192):
            self._public(conn, head, {"kind": "answer_delta", "text": text[offset:offset + 8192]})
        conn.execute("DELETE FROM invstbot_engine_public_event WHERE run_id=? AND seq<?", (head["run_id"], floor))

    def quarantine(self, execution_id, reason):
        with transaction_scope() as conn:
            row = get_execution_binding(conn, execution_id)
            if row:
                _owned(conn, row["user_id"], row["bot_id"], row["run_id"], locking=True)
                self._quarantine_locked(conn,row,reason)

    def _quarantine_locked(self,conn,binding,reason,*,state=None):
        """Release only this binding's current root; preserve unknown costs."""
        state=state or _state(conn,binding["user_id"],binding["bot_id"],binding["run_id"],locking=True)
        current=(state["execution_owner"]==binding["execution_owner"]
                 and int(state["fencing_token"])==int(binding["fencing_token"])
                 and state["phase"] in {"planning","running","finalizing"})
        if current:
            self._fail_root_locked(conn,binding,state,"harness_protocol_failure")
        # Even a stale quarantined writer must be stopped, but it cannot change
        # the successor's fence, outcome, public answer or final reservation.
        conn.execute("UPDATE invstbot_engine_session SET quarantine_execution_id=?,updated_at=? WHERE session_id=? AND writer_execution_id=?",
                     (binding["execution_id"],format_utc_storage(),binding["session_id"],binding["execution_id"]))
        self.control_for_state(binding["execution_id"])
        conn.execute("UPDATE invstbot_harness_binding SET status='quarantined',updated_at=? WHERE execution_id=?",
                     (format_utc_storage(),binding["execution_id"]))

    def _fail_root_locked(self,conn,binding,state,reason):
        if _private_microapp(conn,binding['run_id']):
            from .microapp_worker import MicroAppDomain
            return MicroAppDomain(None,self).fail(conn,binding['run_id'],reason)
        from app.mybot_public_delivery import public_run_text
        from app.mybot_user_event_store import persist_finished
        from app.mybot_output_badcase import record_mybot_output_badcase
        from invstbot_api.agent_gateway.ledger import ModelAttemptLedger
        if reason not in {"harness_protocol_failure","harness_absolute_expiry"}:
            raise ValueError("invalid internal failure reason")
        answer=public_run_text("",status="failed",error=reason).text
        _release(conn,state,"failed","failed")
        conn.execute("UPDATE mybot_run SET answer=?,error=?,finished_at=? WHERE id=?",
                     (answer,reason,format_utc_storage(),binding["run_id"]))
        _event(conn,state,"turn.failed",{"reason_code":reason})
        self.commit_public_terminal(conn,binding,answer=answer,status="failed")
        persist_finished(conn,user_id=binding["user_id"],bot_id=binding["bot_id"],run_id=binding["run_id"],status="failed")
        record_mybot_output_badcase(user_id=binding["user_id"],bot_id=binding["bot_id"],run_id=binding["run_id"],
            status="failed",diagnostics=[{"kind":"timeout" if reason=="harness_absolute_expiry" else "internal_diagnostics","message":reason}])
        ModelAttemptLedger().release_final_hold(binding["user_id"],binding["bot_id"],binding["run_id"])

    def apply_snapshot(self, snapshot, *, accept_terminal=None):
        """Replace a trimmed private prefix only from a verified full snapshot."""
        validate("ExecutionSnapshot", snapshot)
        body = {k: v for k, v in snapshot.items() if k != "snapshot_sha256"}
        if digest(body) != snapshot["snapshot_sha256"]:
            raise EngineConflict("EVENT_INTEGRITY")
        context = self.execution_context(snapshot["execution_id"])
        if not context:
            raise EngineConflict("CAPABILITY_DENIED")
        identity = context["binding"]
        with transaction_scope() as conn:
            run = _owned(conn, identity["user_id"], identity["bot_id"], identity["run_id"], locking=True)
            state = _state(conn, identity["user_id"], identity["bot_id"], identity["run_id"], locking=True)
            binding = get_execution_binding(conn, identity["execution_id"], locking=True)
            for key in ("run_id", "session_id", "execution_owner", "fencing_token"):
                if str(snapshot[key]) != str(binding[key]):
                    raise EngineConflict("EVENT_INTEGRITY")
            through = int(snapshot["snapshot_through_seq"])
            if through < int(binding["event_seq"]) or through > int(snapshot["last_event_seq"]):
                raise EngineConflict("EVENT_INTEGRITY")
            from .authority import resolve_execution
            authority = resolve_execution(conn, binding["execution_id"])
            live = (authority is not None and authority.active
                    and authority.lease_until_epoch > utc_now().timestamp()
                    and state["phase"] in {"planning", "running", "finalizing"}
                    and state["execution_owner"] == binding["execution_owner"] == run["execution_owner"]
                    and int(state["fencing_token"]) == int(binding["fencing_token"])
                    and int(state["active_plan_version"]) == snapshot["plan_version"])
            # Record the replacement proof, not synthetic model/tool events.
            conn.execute("UPDATE invstbot_harness_binding SET event_seq=?,updated_at=? WHERE execution_id=?", (through, format_utc_storage(), binding["execution_id"]))
            self.enqueue_ack(conn,binding,through)
            head = self._head(conn, binding)
            if live:
                head.update(source_execution_id=binding["execution_id"], answer_revision=snapshot["answer_revision"],
                            draft_text=snapshot["answer_text"], closed=0)
                self._publish_answer(conn, head, complete=snapshot["status"] == "closed")
                conn.execute("UPDATE invstbot_engine_public_head SET source_execution_id=?,answer_revision=?,last_seq=?,draft_text=?,published_text=?,closed=0,updated_at=? WHERE run_id=?",
                             (head["source_execution_id"], head["answer_revision"], head["last_seq"], head["draft_text"], head["published_text"], format_utc_storage(), binding["run_id"]))
            checkpoint = snapshot["checkpoint"]
            if checkpoint:
                session = conn.execute("SELECT * FROM invstbot_engine_session WHERE session_id=?" + _suffix(conn), (binding["session_id"],)).fetchone()
                if session and session["writer_execution_id"] == binding["execution_id"]:
                    prior_checkpoint = json.loads(session["checkpoint_json"]) if session["checkpoint_json"] else None
                    if (checkpoint["session_revision"] < int(session["session_revision"])
                            or (prior_checkpoint and checkpoint["session_revision"] == int(session["session_revision"])
                                and checkpoint != prior_checkpoint)):
                        raise EngineConflict("EVENT_INTEGRITY")
                    conn.execute("UPDATE invstbot_engine_session SET checkpoint_json=?,session_revision=?,updated_at=? WHERE session_id=?",
                                 (_json(checkpoint), checkpoint["session_revision"], format_utc_storage(), binding["session_id"]))
            if snapshot["status"] == "closed":
                conn.execute("UPDATE invstbot_harness_binding SET status='closed',updated_at=? WHERE execution_id=?", (format_utc_storage(), binding["execution_id"]))
                conn.execute("UPDATE invstbot_engine_session SET writer_execution_id=NULL,updated_at=? WHERE session_id=? AND writer_execution_id=?", (format_utc_storage(), binding["session_id"], binding["execution_id"]))
                if live and accept_terminal:
                    accept_terminal(conn, binding, {"outcome": snapshot["outcome"], "candidate": snapshot["terminal_candidate"], "stop_reason": snapshot["stop_reason"]})
            return {"acked_seq": through, "live": live}

    def enqueue_ack(self,conn,binding,seq):
        """An accepted durable inbox prefix retains its ACK across crashes."""
        self.enqueue(conn,user_id=binding["user_id"],bot_id=binding["bot_id"],run_id=binding["run_id"],
                     execution_id=binding["execution_id"],kind="ack",
                     payload={"execution_id":binding["execution_id"],"acked_seq":int(seq)},
                     message_id=f"ack:{binding['execution_id']}:{int(seq)}")

    def public_stream(self, conn, run_id, *, cache=None):
        from app.mybot_harness_binding import _database_identity
        identity=(_database_identity(conn),int(run_id))
        if cache is not None and cache.get("engine_database_run")!=identity:
            for key in ("engine_pin","engine_fingerprint","engine_result"):
                cache.pop(key,None)
            cache["engine_database_run"]=identity
        pin=cache.get("engine_pin") if cache is not None else None
        if pin is None:
            pin=get_run_binding(conn,int(run_id))
            # Only a recorded pin is immutable. Do not freeze an unpinned
            # admission before its transaction has chosen the runtime.
            if pin is not None and cache is not None:cache["engine_pin"]=pin
        if pin is None or pin["runtime_backend"]=="legacy":
            return None
        if pin["runtime_backend"]!="agim":
            raise EngineConflict("PROTOCOL_UNSUPPORTED")
        if _private_microapp(conn,run_id):raise EngineConflict('CAPABILITY_DENIED')
        head = conn.execute("SELECT last_seq,closed FROM invstbot_engine_public_head WHERE run_id=?", (int(run_id),)).fetchone()
        if not head:
            return None
        fingerprint = ("agim", int(head["last_seq"]), bool(head["closed"]))
        if cache is not None and cache.get("engine_fingerprint") == fingerprint:
            return cache["engine_result"]
        rows = conn.execute("SELECT payload_json FROM invstbot_engine_public_event WHERE run_id=? ORDER BY seq", (int(run_id),)).fetchall()
        value = ([json.loads(r["payload_json"]) for r in rows], bool(head["closed"]))
        if cache is not None:
            cache.update(engine_fingerprint=fingerprint, engine_result=value)
        return value
