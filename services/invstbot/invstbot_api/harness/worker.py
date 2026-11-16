"""Platform ControlWorker for the remote Agim lifecycle.

Only SQL outbox/inbox state survives this process. Short capabilities are minted
at delivery time. The runtime owns its native tool loop; this supervisor never
replays a model request or invokes a business tool itself.
"""
from __future__ import annotations

import asyncio
import json
import inspect
import logging
import os
import uuid
from pathlib import Path

import httpx

from app.db import get_conn, transaction_scope
from app.mybot_turn_controller import TurnController
from app.mybot_turn_store import claim_turn, _release, _event
from app.time_semantics import utc_now, parse_timestamp

from .authority import resolve_execution
from .builder import ExecutionBuilder
from .client import HarnessClient, HarnessTransportError
from .contracts import utc_millis
from .store import EngineStore, EngineConflict
from .tokens import PlatformTokenIssuer, SigningKey

log = logging.getLogger(__name__)
_PROTOCOL_FAILURES = {"EVENT_INTEGRITY", "PROTOCOL_INVALID", "PROTOCOL_UNSUPPORTED", "SCHEMA_INVALID", "SESSION_CONFLICT", "IDEMPOTENCY_CONFLICT"}


def load_issuer(path):
    config = json.loads(Path(path).read_text())
    def key(name):
        item = config[name]
        return SigningKey.from_pem(issuer=item["issuer"], kid=item["kid"], pem=Path(item["private_key_file"]).read_bytes())
    return PlatformTokenIssuer(service_key=key("service"), execution_key=key("execution"))


class HarnessWorker:
    def __init__(self, settings, issuer, *, store=None, gateway=None, builder=None,
                 client_factory=HarnessClient, terminal_acceptor=None, child_supervisor=None):
        from invstbot_api.agent_gateway.store import GatewayStore
        self.settings, self.issuer = settings, issuer
        self.store, self.gateway = store or EngineStore(), gateway or GatewayStore()
        self.builder = builder or ExecutionBuilder(self.gateway, self.store)
        self.clients = {name: client_factory(endpoint, issuer) for name, endpoint in settings.pools.items()}
        self.owner = "control_" + uuid.uuid4().hex
        self.monitors = {}
        self.checked_pools = set()
        self.pool_features={}
        self.pool_failures = {}
        self.monitor_retry_after = {}
        self.monitor_failures = {}
        self.stopping = False
        self.terminal_acceptor = terminal_acceptor or self.accept_terminal
        self.child_supervisor=child_supervisor
        from .microapp_worker import MicroAppDomain
        self.microapp=MicroAppDomain(self.gateway,self.store)
        from invstbot_api.retention import RetentionStore, RetentionPolicy
        self.retention = RetentionStore(RetentionPolicy.from_environment(os.environ))
        self._retention_at = 0
        self._retention_task = None

    @classmethod
    def from_environment(cls, settings):
        from app.service_role import require_execution, current_role
        require_execution()
        if current_role() not in {"combined", "control"}:
            raise RuntimeError("Agim control supervisor requires Control role")
        path = os.environ.get("INVSTBOT_CONTROL_SIGNING_FILE")
        if not path:
            raise ValueError("explicit INVSTBOT_CONTROL_SIGNING_FILE required")
        from invstbot_api.migrate import check_schema
        with get_conn() as conn:
            check_schema(conn)  # Read-only readiness; never repair on startup.
        worker=cls(settings,load_issuer(path))
        from .child_worker import ChildSupervisor
        worker.child_supervisor=ChildSupervisor(settings,worker.issuer,clients=worker.clients)
        return worker

    def _client(self, binding):
        endpoint = self.settings.endpoint_for(runtime_pin=binding["runtime_version"], instance_id=binding["instance_id"])
        name = next(name for name, item in self.settings.pools.items() if item == endpoint)
        return name, self.clients[name]

    async def aclose(self):
        self.stopping = True
        if self._retention_task is not None:
            self._retention_task.cancel()
            await asyncio.gather(self._retention_task, return_exceptions=True)
        if self.child_supervisor is not None:await self.child_supervisor.aclose()
        tasks = list(self.monitors.values())
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.gather(*(client.aclose() for client in self.clients.values()), return_exceptions=True)

    @staticmethod
    def _authorization(execution_id):
        with get_conn() as conn:
            grant = resolve_execution(conn, execution_id)
        if grant is None or not grant.active or grant.lease_until_epoch <= utc_now().timestamp():
            return None
        return {"identity": dict(grant.identity), "expires_at": grant.lease_until_epoch}

    async def _check_pool(self, name, client, *, refresh=False):
        if name in self.pool_failures:
            raise HarnessTransportError(self.pool_failures[name],status=422)
        if refresh or name not in self.checked_pools:
            try:
                capabilities=await client.capabilities()
                self.pool_features[name]=set((capabilities or {}).get('features',[]))
            except (HarnessTransportError,ValueError) as exc:
                code=getattr(exc,"code","SCHEMA_INVALID")
                if code in _PROTOCOL_FAILURES:self.pool_failures[name]=code
                raise
            self.checked_pools.add(name)

    async def deliver_once(self):
        # Controls have a separate SQL priority and are not blocked by the run
        # concurrency semaphore or an open long-lived event stream.
        for item in await asyncio.to_thread(self.store.deliveries):
            row = await asyncio.to_thread(self.store.claim_delivery, item["message_id"], self.owner)
            if not row:
                continue
            try:
                context = await asyncio.to_thread(self.store.execution_context, row["execution_id"])
                if context is None:
                    raise EngineConflict("CAPABILITY_DENIED")
                name, client = self._client(context["binding"])
                await self._check_pool(name, client, refresh=row['kind'] == 'create')
                body = json.loads(row["payload_json"])
                if row["kind"] == "control":
                    await client.control(body)
                elif row["kind"] == "ack":
                    await client.ack(body["execution_id"],body["acked_seq"])
                else:
                    from .microapp_store import get_micro_binding
                    def micro():
                        with get_conn() as conn:return get_micro_binding(conn,row['run_id'])
                    if await asyncio.to_thread(micro) and 'microapp-executions' not in self.pool_features.get(name,set()):
                        raise EngineConflict('PROTOCOL_UNSUPPORTED')
                    auth = await asyncio.to_thread(self._authorization, row["execution_id"])
                    if auth is None:
                        # A user may cancel while a create is still in outbox.
                        await asyncio.to_thread(self.store.finish_delivery, row["message_id"], self.owner,
                                                error_code="LEASE_LOST", permanent=True)
                        continue
                    snapshot = await client.create(body, key=row["message_id"], **auth)
                    self._verify_remote_identity(context["binding"], snapshot)
                await asyncio.to_thread(self.store.finish_delivery, row["message_id"], self.owner)
            except (EngineConflict, HarnessTransportError, httpx.HTTPError, ValueError) as exc:
                code = getattr(exc, "code", "UPSTREAM_UNAVAILABLE")
                if row["kind"] == "control" and getattr(exc, "status", None) == 404 and code == "NOT_FOUND":
                    closed = await asyncio.to_thread(self.store.close_absent_execution, row["execution_id"])
                    if closed:
                        await asyncio.to_thread(self.store.finish_delivery, row["message_id"], self.owner)
                        continue
                if row["kind"] == "ack" and getattr(exc,"status",None)==404 and code=="NOT_FOUND":
                    # The authenticated runtime already retired that execution;
                    # no remote prefix remains to retain or acknowledge.
                    await asyncio.to_thread(self.store.finish_delivery,row["message_id"],self.owner)
                    continue
                # A create can time out after remote acceptance. Its stable
                # execution/idempotency key is retried; a new run is not made.
                permanent = code in _PROTOCOL_FAILURES
                await asyncio.to_thread(self.store.finish_delivery, row["message_id"], self.owner,
                                        error_code=code, permanent=permanent)
                if permanent:
                    await asyncio.to_thread(self.store.quarantine, row["execution_id"], code)
                log.warning("harness delivery run=%s kind=%s code=%s", row["run_id"], row["kind"], code)

    @staticmethod
    def _verify_remote_identity(binding, snapshot):
        for key in ("run_id", "execution_id", "session_id", "execution_owner", "fencing_token"):
            if str(binding[key]) != str(snapshot[key]):
                raise EngineConflict("EVENT_INTEGRITY")

    def _claim_and_prepare(self, candidate):
        uid, bid, rid = (int(candidate[key]) for key in ("user_id", "bot_id", "run_id"))
        lease = claim_turn(uid, bid, rid, runtime_backend="agim", lease_seconds=60)
        if not lease:
            return None
        ctrl = TurnController.from_lease(uid, bid, rid, lease)
        try:
            with get_conn() as conn:
                from app.mybot_harness_binding import get_run_binding
                pin = get_run_binding(conn, rid)
            endpoint = self.settings.endpoint_for(runtime_pin=pin["runtime_version"])
            pool_name=next(name for name,item in self.settings.pools.items() if item==endpoint)
            if pool_name in self.pool_failures:
                raise EngineConflict(self.pool_failures[pool_name])
            from .microapp_store import get_micro_binding
            with get_conn() as conn:micro=get_micro_binding(conn,rid)
            return (self.microapp.builder if micro else self.builder).prepare(ctrl, endpoint, pin["runtime_version"])
        except Exception as exc:
            # Preparation performs no external I/O. Release the claim, retaining
            # the accepted request and its immutable engine pin for a retry.
            import sqlite3
            code = exc.args[0] if exc.args else None
            retry_db = isinstance(exc, sqlite3.OperationalError) and (
                code in {1020, 1040, 1205, 1213, 2002, 2003, 2006, 2013}
                or getattr(exc, "sqlite_errorcode", None) in {sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED})
            retry = (isinstance(exc, EngineConflict) and exc.code == "SESSION_CONFLICT") or retry_db
            if not retry:
                from .microapp_store import get_micro_binding
                with get_conn() as conn:micro=get_micro_binding(conn,rid)
                if micro:
                    with transaction_scope() as conn:self.microapp.fail(conn,rid,getattr(exc,'code','PREPARATION_FAILED'))
                    return {'preparation_failed':True,'callbacks':[],'controllers':[]}
                from app.mybot import _finish_run
                from app.mybot_turn_context import bind_turn_controller, reset_turn_controller
                callbacks = []
                token = bind_turn_controller(ctrl, user_id=uid, bot_id=bid, run_id=rid)
                try:
                    with transaction_scope() as conn:
                        ctrl._guard(conn)
                        code = getattr(exc, "code", "PREPARATION_FAILED")
                        _finish_run(rid, status="failed", error="harness_" + str(code),
                                    _loop_callbacks=callbacks, _defer_flush=True)
                        self.store.commit_public_terminal(conn, {"run_id": rid, "user_id": uid, "bot_id": bid,
                            "execution_id": "admission_" + str(rid)}, answer="这次暂时无法回复，请稍后再试。", status="failed")
                finally:
                    reset_turn_controller(token)
                log.warning("harness preparation rejected run=%s code=%s", rid, code)
                return {"preparation_failed": True, "callbacks": callbacks, "controllers": [ctrl]}
            with transaction_scope() as conn:
                state = ctrl._guard(conn)
                _release(conn, state, "queued")
                _event(conn, state, "turn.queued", {"reason_code": "harness_prepare_retry"})
            raise

    async def reconcile_once(self):
        from invstbot_api.agent_gateway.ledger import ModelAttemptLedger
        await asyncio.to_thread(self.microapp.reconcile)
        for root in await asyncio.to_thread(self.store.terminal_final_holds):
            await asyncio.to_thread(ModelAttemptLedger().release_final_hold,root["user_id"],root["bot_id"],root["run_id"])
        await asyncio.to_thread(self.store.recover_expired)
        bindings = await asyncio.to_thread(self.store.active_bindings)
        for binding in bindings:
            await asyncio.to_thread(self.store.control_for_state, binding["execution_id"])
            context = await asyncio.to_thread(self.store.execution_context, binding["execution_id"])
            if context and context["state"]["phase"] in {"completed", "partial", "failed", "cancelled"}:
                from invstbot_api.agent_gateway.ledger import ModelAttemptLedger
                await asyncio.to_thread(ModelAttemptLedger().release_final_hold, binding["user_id"], binding["bot_id"], binding["run_id"])
        # Monitor every live binding independently of new admission. Turning a
        # rollout off does not orphan already pinned remote executions.
        for binding in bindings:
            eid = binding["execution_id"]
            if eid not in self.monitors and asyncio.get_running_loop().time()>=self.monitor_retry_after.get(eid,0):
                self.monitors[eid] = asyncio.create_task(self.monitor(eid), name="agim:" + eid)
        for eid, task in list(self.monitors.items()):
            if task.done():
                self.monitors.pop(eid)
                try:
                    task.result()
                except asyncio.CancelledError:
                    pass
                except Exception:
                    count=min(5,self.monitor_failures.get(eid,0)+1)
                    self.monitor_failures[eid]=count
                    self.monitor_retry_after[eid]=asyncio.get_running_loop().time()+min(30,2**count)
                    log.exception("harness monitor failed execution=%s", eid)
                else:
                    self.monitor_failures.pop(eid,None);self.monitor_retry_after.pop(eid,None)
        active_ids={binding["execution_id"] for binding in bindings}
        for eid in set(self.monitor_retry_after)-active_ids:
            self.monitor_retry_after.pop(eid,None);self.monitor_failures.pop(eid,None)
        capacity = self.settings.max_parallel_runs - sum(1 for b in bindings if b["status"] in {"accepted", "running"})
        for candidate in (await asyncio.to_thread(self.store.agim_candidates, max(1, capacity)))[:max(0, capacity)]:
            try:
                prepared = await asyncio.to_thread(self._claim_and_prepare, candidate)
                if prepared and prepared.get("preparation_failed"):
                    await self._after_commit(prepared["callbacks"], prepared["controllers"])
            except Exception:
                log.exception("harness prepare failed run=%s", candidate["run_id"])

    async def run_forever(self):
        while not self.stopping:
            try:
                await self.reconcile_once()
                await self.deliver_once()
                if self.child_supervisor is not None:await self.child_supervisor.tick()
                now = asyncio.get_running_loop().time()
                if self._retention_task is not None and self._retention_task.done():
                    try: self._retention_task.result()
                    except asyncio.CancelledError: pass
                    except Exception: log.exception('harness retention sweep failed')
                    self._retention_task = None
                if self.retention.policy.enabled and self._retention_task is None and now >= self._retention_at:
                    self._retention_at = now + self.retention.policy.interval_seconds
                    self._retention_task = asyncio.create_task(self.retention_once(), name='agim-retention')
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("harness control sweep failed")
            await asyncio.sleep(self.settings.poll_seconds)

    async def retention_once(self):
        if not self.retention.policy.enabled:
            return None
        eligible = set()
        for name, client in self.clients.items():
            try:
                await self._check_pool(name, client, refresh=True)
                if 'session-retirement' in self.pool_features.get(name, set()):
                    eligible.add(self.settings.pools[name].instance_id)
            except (EngineConflict, HarnessTransportError, httpx.HTTPError, ValueError) as exc:
                log.warning('harness retention pool=%s code=%s', name, getattr(exc, 'code', 'UPSTREAM_UNAVAILABLE'))
        pending = await asyncio.to_thread(self.retention.claim_retirements, self.owner, eligible_instances=frozenset(eligible))
        for item in pending:
            try:
                _, client = self._client(item['anchor'])
                receipt = await client.control(item['control'])
                await asyncio.to_thread(self.retention.finish_retirement, item['session_id'], self.owner, item['control_id'], receipt)
            except (EngineConflict, HarnessTransportError, httpx.HTTPError, ValueError) as exc:
                await asyncio.to_thread(self.retention.finish_retirement, item['session_id'], self.owner, item['control_id'])
                log.warning('harness retirement session=%s code=%s', item['session_id'], getattr(exc, 'code', 'UPSTREAM_UNAVAILABLE'))
        return await asyncio.to_thread(self.retention.sweep)

    def _renew(self, execution_id):
        context = self.store.execution_context(execution_id)
        if context is None or context["binding"]["status"] not in {"accepted", "running"}:
            return None
        b = context["binding"]
        ctrl = TurnController(b["user_id"], b["bot_id"], b["run_id"], b["execution_owner"], b["fencing_token"])
        ctrl.heartbeat(lease_seconds=60)
        from .microapp_store import get_micro_binding
        with get_conn() as conn:micro=get_micro_binding(conn,b['run_id'])
        if micro:self.microapp.store.renew(b['run_id'])
        context = self.store.execution_context(execution_id)
        auth = self._authorization(execution_id)
        if auth is None:
            return None
        state = context["state"]
        body = {"execution_id": execution_id, "lease_until": utc_millis(parse_timestamp(state["lease_until"])),
                "goal_revision": int(state["goal_revision"]), "plan_version": int(state["active_plan_version"])}
        return body, auth

    async def _heartbeat(self, eid, client):
        while not self.stopping:
            await asyncio.sleep(self.settings.heartbeat_seconds)
            try:
                renewal = await asyncio.to_thread(self._renew, eid)
                if renewal is None:
                    return
                body, auth = renewal
                await client.renew(body, key=f"renew:{eid}:{body['lease_until']}", **auth)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                # A failed renewal grants nothing. Native and Gateway both
                # stop at their already acknowledged lease, never fail open.
                log.warning("harness renewal execution=%s code=%s", eid, getattr(exc, "code", "LEASE_LOST"))

    async def monitor(self, execution_id):
        heartbeat = None
        try:
            context = await asyncio.to_thread(self.store.execution_context, execution_id)
            if context is None:
                return
            name, client = self._client(context["binding"])
            await self._check_pool(name, client, refresh=True)
            # A restarted Control process first checks the signed remote identity;
            # it does not restart native I/O or change execution/session ownership.
            snapshot = await client.snapshot(execution_id)
            self._verify_remote_identity(context["binding"], snapshot)
            heartbeat = asyncio.create_task(self._heartbeat(execution_id, client))
            while not self.stopping:
                context = await asyncio.to_thread(self.store.execution_context, execution_id)
                if context is None or context["binding"]["status"] in {"closed", "quarantined"}:
                    return
                cursor = int(context["binding"]["event_seq"])
                if cursor < int(snapshot["replay_floor_seq"]) - 1:
                    result, callbacks, ctrl = await asyncio.to_thread(self._apply_snapshot, snapshot)
                    await self._after_commit(callbacks, ctrl)
                    await client.ack(execution_id, result["acked_seq"])
                    if snapshot["status"] == "closed":
                        return
                    cursor = result["acked_seq"]
                try:
                    async for event in client.events(execution_id, cursor):
                        result, callbacks, ctrl = await asyncio.to_thread(self._apply_event, event)
                        await self._after_commit(callbacks, ctrl)
                        await client.ack(execution_id, result["acked_seq"])
                        if event["type"] == "execution.closed":
                            return
                    snapshot = await client.snapshot(execution_id)
                    self._verify_remote_identity(context["binding"], snapshot)
                    if snapshot["status"] == "closed" and int(snapshot["last_event_seq"]) == cursor:
                        return
                except HarnessTransportError as exc:
                    if exc.code in {"SNAPSHOT_REQUIRED", "EVENT_GAP"}:
                        snapshot = await client.snapshot(execution_id)
                        result, callbacks, ctrl = await asyncio.to_thread(self._apply_snapshot, snapshot)
                        await self._after_commit(callbacks, ctrl)
                        await client.ack(execution_id, result["acked_seq"])
                        if snapshot["status"] == "closed":
                            return
                    else:
                        raise
        except (EngineConflict, HarnessTransportError, ValueError) as exc:
            code=getattr(exc,"code","SCHEMA_INVALID")
            if code in _PROTOCOL_FAILURES:
                await asyncio.to_thread(self.store.quarantine, execution_id, code)
            raise
        finally:
            if heartbeat is not None:
                heartbeat.cancel()
                await asyncio.gather(heartbeat, return_exceptions=True)

    def _apply(self, value, *, snapshot=False):
        callbacks, controllers = [], []
        def accept(conn, binding, terminal):
            ctrl = TurnController(binding["user_id"], binding["bot_id"], binding["run_id"], binding["execution_owner"], binding["fencing_token"])
            self.terminal_acceptor(conn, binding, terminal, ctrl=ctrl, callbacks=callbacks)
            controllers.append(ctrl)
        result = (self.store.apply_snapshot if snapshot else self.store.apply_event)(value, accept_terminal=accept)
        return result, callbacks, controllers

    def _apply_event(self, value):
        return self._apply(value)

    def _apply_snapshot(self, value):
        return self._apply(value, snapshot=True)

    @staticmethod
    async def _after_commit(callbacks, controllers):
        for ctrl in controllers:
            await asyncio.to_thread(ctrl.flush_changes)
        for callback, args, kwargs in callbacks:
            try:
                if inspect.iscoroutinefunction(callback):
                    await callback(*args, **kwargs)
                else:
                    # Product notifications and peer delivery include SQL.
                    # Follow the existing async finalizer's thread boundary.
                    result = await asyncio.to_thread(callback, *args, **kwargs)
                    if inspect.isawaitable(result):
                        await result
            except Exception:
                # Terminal/product events are already durable. A best-effort
                # follow-up cannot undo the inbox or prevent its durable ACK.
                log.exception("harness completion follow-up failed callback=%s", getattr(callback, "__name__", "callback"))

    def accept_terminal(self, conn, binding, terminal, *, ctrl, callbacks):
        from .microapp_store import get_micro_binding
        if get_micro_binding(conn,ctrl.run_id):
            return self.microapp.accept(conn,binding,terminal,ctrl)
        from app.mybot import _finish_run
        from app.mybot_turn_context import bind_turn_controller, reset_turn_controller
        from invstbot_api.agent_gateway.ledger import ModelAttemptLedger
        candidate = terminal.get("candidate")
        from .io_state import has_unresolved_io
        if not candidate and has_unresolved_io(conn, ctrl.run_id):
            state = ctrl._guard(conn)
            _release(conn, state, "paused")
            _event(conn, state, "turn.paused", {"reason_code": "harness_resume_required"})
            return
        if terminal["outcome"] == "interrupted":
            session = conn.execute("SELECT checkpoint_json FROM invstbot_engine_session WHERE session_id=?", (binding["session_id"],)).fetchone()
            state = ctrl._guard(conn)
            if session and session["checkpoint_json"] and parse_timestamp(state["expires_at"]) > utc_now():
                _release(conn, state, "queued")
                _event(conn, state, "turn.queued", {"reason_code": "harness_checkpoint_recovery"})
                return
        answer = ""
        if candidate:
            answer = candidate["answer_text"]
            if candidate.get("answer_ref"):
                answer = self.gateway.read_owned_blob(binding["user_id"], binding["bot_id"], binding["run_id"],
                                                     binding["execution_id"], candidate["answer_ref"]).decode("utf-8", errors="strict")
            current=ctrl._guard(conn)
            context = self.gateway.call_context(dict(binding,goal_revision=current["goal_revision"],plan_version=current["active_plan_version"]))
            if context.get("_mybot_research_evidence_state") or context.get("_mybot_research_findings_state"):
                from app.mybot_local import _persist_research_result
                from app.mybot_research import build_research_spec
                from dataclasses import asdict
                from types import SimpleNamespace
                from zoneinfo import ZoneInfo
                row = conn.execute("SELECT user_message,origin FROM mybot_run WHERE id=?", (ctrl.run_id,)).fetchone()
                state = ctrl._guard(conn)
                text = str(row["user_message"] or "")
                spec = build_research_spec(text, user_turn=row["origin"] == "message",
                                          now=parse_timestamp(state["created_at"]).astimezone(ZoneInfo("Asia/Shanghai")))
                context.update(run_id=ctrl.run_id, user_id=ctrl.user_id, bot_id=ctrl.bot_id,
                               _mybot_work_turn=ctrl, _mybot_research_spec=asdict(spec))
                result = SimpleNamespace(answer=answer, error="failed" if candidate["proposed_outcome"] == "failed" else None,
                    finish_reason="agim_partial" if candidate["proposed_outcome"] == "partial" else "agim_completed",
                    termination_reason="native_candidate")
                _persist_research_result(context, text, answer, result)
        status = candidate["proposed_outcome"] if candidate else "failed"
        # Engine success is a proposal. TurnController.finalize performs the
        # authoritative required-task/dependency acceptance before publishing.
        token = bind_turn_controller(ctrl, user_id=ctrl.user_id, bot_id=ctrl.bot_id, run_id=ctrl.run_id)
        try:
            _finish_run(ctrl.run_id, status=status, answer=answer,
                        error="" if candidate else "harness_" + str(terminal.get("stop_reason") or terminal["outcome"]),
                        _loop_callbacks=callbacks, _defer_flush=True)
        finally:
            reset_turn_controller(token)
        row = conn.execute("SELECT status,answer,error FROM mybot_run WHERE id=?", (ctrl.run_id,)).fetchone()
        self.store.commit_public_terminal(conn, binding, answer=str(row["answer"] or ""), status=row["status"])
        ModelAttemptLedger().release_final_hold(ctrl.user_id, ctrl.bot_id, ctrl.run_id)
