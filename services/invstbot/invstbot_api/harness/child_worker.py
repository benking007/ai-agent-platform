"""Control supervisor for private, depth-one children of a product execution.

Connections may replay an existing child's private inbox. This supervisor never
creates a second product run, restarts an unknown model request, accepts native
usage, or invokes the root finalizer. Result acceptance belongs to the platform
join operation after this native candidate has been durably collected.
"""
from __future__ import annotations

import asyncio
import json
import logging
import uuid

import httpx

from app.db import get_conn,transaction_scope
from app.time_semantics import utc_now,parse_timestamp

from .client import HarnessClient,HarnessTransportError
from .contracts import utc_millis
from .children import ChildStore
from .child_builder import ChildExecutionBuilder
from .child_runtime_store import ChildRuntimeStore,ChildRuntimeConflict
from .store import EngineConflict


log=logging.getLogger(__name__)
_PERMANENT={"EVENT_INTEGRITY","SCHEMA_INVALID","PROTOCOL_INVALID","PROTOCOL_UNSUPPORTED","IDEMPOTENCY_CONFLICT","SESSION_CONFLICT","CHILD_SCOPE_INVALID","CHILD_SLICE_INVALID","CHILD_MODEL_POLICY_INVALID","CHILD_RECURSION_DENIED"}


class ChildSupervisor:
    MAX_MONITORS=32
    MAX_TRANSPORT_FAILURES=3

    def __init__(self,settings,issuer,*,children=None,runtime=None,builder=None,clients=None,client_factory=HarnessClient):
        self.settings,self.issuer=settings,issuer
        self.children=children or ChildStore()
        self.runtime=runtime or ChildRuntimeStore(self.children)
        self.builder=builder or ChildExecutionBuilder(self.children,self.runtime)
        self.owns_clients=clients is None
        self.clients=clients if clients is not None else {name:client_factory(endpoint,issuer) for name,endpoint in settings.pools.items()}
        self.owner="child_control_"+uuid.uuid4().hex
        self.monitors={};self.retries={};self.failures={};self.checked=set();self.stopping=False

    def _client(self,row):
        endpoint=self.settings.endpoint_for(runtime_pin=row["runtime_version"],instance_id=row["instance_id"])
        name=next(name for name,item in self.settings.pools.items() if item==endpoint)
        return name,self.clients[name]

    async def _check(self,name,client):
        if name not in self.checked:
            caps=await client.capabilities()
            if "child-executions" not in caps["features"]:raise ChildRuntimeConflict("PROTOCOL_UNSUPPORTED")
            self.checked.add(name)

    def _inventory(self):
        with get_conn() as conn:
            rows=conn.execute("SELECT execution_id FROM invstbot_harness_child WHERE status IN ('queued','preparing','accepted','running') "
                "ORDER BY created_at,execution_id LIMIT 100").fetchall()
            rows+=conn.execute("SELECT r.execution_id FROM invstbot_child_runtime r JOIN invstbot_harness_child c ON c.execution_id=r.execution_id "
                "WHERE r.native_status IN ('prepared','accepted','running','quiescing') AND c.status IN ('cancelled','unknown','quarantined') "
                "ORDER BY r.execution_id LIMIT 100").fetchall()
        return [row["execution_id"] for row in rows]

    def _authorization(self,eid):
        with get_conn() as conn:
            row=self.children.guard(conn,eid,locking=False,require_active=False)
        if not row["active"] or row["effective_lease_epoch"]<=utc_now().timestamp():return None
        return {"identity":row["identity"],"expires_at":row["effective_lease_epoch"]}

    @staticmethod
    def _live(conn,row):return bool(row["active"] and row["effective_lease_epoch"]>utc_now().timestamp())

    def _terminal(self,conn,row,data,active):
        # The complete native outcome is only a private proposal. The join API
        # checks its artifact/evidence receipts and current parent/task binding.
        self.children.terminal(conn,row["execution_id"],"closed" if active else "cancelled",candidate=data if active else None,
            error_code=None if active else "PARENT_REVOKED")

    def _revoke(self,eid,reason,status="cancelled"):
        with transaction_scope() as conn:
            row=self.children.terminal(conn,eid,status,error_code=reason)
            if row["status"]=="closed":return row
            state=self.runtime._state(conn,eid,locking=True)
            if state is None or state["native_status"]=="closed":return row
            issued=json.loads(state["descriptor_json"])
            fence=max(int(row["fencing_token"]),int(issued["fencing_token"])+1)
            message=f"child-ctl:{eid}:{fence}"
            old=conn.execute("SELECT payload_json FROM invstbot_child_delivery WHERE message_id=?",(message,)).fetchone()
            if old:return row
            body={"control_id":message,"run_id":str(row["run_id"]),"execution_id":eid,"operation":"cancel",
                "previous_fencing_token":int(issued["fencing_token"]),"committed_fencing_token":fence,
                "committed_plan_version":int(row["plan_version"]),"reason":"platform_child_revoked","committed_at":utc_millis(utc_now())}
            self.runtime.enqueue(conn,row,"control",body,message)
            return row

    def _apply_event(self,event):return self.runtime.apply_event(event,live=self._live,terminal=self._terminal)
    def _apply_snapshot(self,snapshot):return self.runtime.apply_snapshot(snapshot,live=self._live,terminal=self._terminal)

    def _mark_absent(self,eid):
        with transaction_scope() as conn:
            row=self.children.guard(conn,eid,require_active=False)
            if row["active"]:return False
            self.children.terminal(conn,eid,"cancelled",error_code="CHILD_NOT_FOUND")
            conn.execute("UPDATE invstbot_child_runtime SET native_status='closed',updated_at=? WHERE execution_id=?",(utc_millis(utc_now()),eid))
            return True

    async def tick(self):
        from app.service_role import require_control_consumer
        require_control_consumer()
        for eid,task in list(self.monitors.items()):
            if not task.done():continue
            self.monitors.pop(eid)
            try:task.result()
            except asyncio.CancelledError:pass
            except Exception as exc:
                count=self.failures.get(eid,0)+1;self.failures[eid]=count
                self.retries[eid]=asyncio.get_running_loop().time()+min(30,2**min(count,5))
                if count>=self.MAX_TRANSPORT_FAILURES:
                    await asyncio.to_thread(self._revoke,eid,"CHILD_TRANSPORT_UNKNOWN","unknown")
                log.warning("child monitor interrupted execution=%s code=%s",eid,getattr(exc,"code","UPSTREAM_UNAVAILABLE"))
            else:self.failures.pop(eid,None);self.retries.pop(eid,None)
        ids=await asyncio.to_thread(self._inventory)
        for eid in ids:
            context=await asyncio.to_thread(self.runtime.context,eid)
            child=context["child"]
            deadlines=[parse_timestamp(child[key]) for key in ("active_deadline","absolute_expires_at")]
            if not child["parent_active"]:
                await asyncio.to_thread(self._revoke,eid,"PARENT_REVOKED")
            elif not all(deadlines) or min(deadlines)<=utc_now():
                await asyncio.to_thread(self._revoke,eid,"CHILD_DEADLINE_EXHAUSTED")
            owner_lease=parse_timestamp(child["control_lease_until"]) if child["control_lease_until"] else None
            if child["control_owner"] not in {None,self.owner} and owner_lease and owner_lease>utc_now():continue
            if len(self.monitors)>=self.MAX_MONITORS:continue
            if eid not in self.monitors and asyncio.get_running_loop().time()>=self.retries.get(eid,0):
                self.monitors[eid]=asyncio.create_task(self.monitor(eid),name="agim-child:"+eid)
        retained=set(ids)|set(self.monitors)
        for eid in set(self.retries)-retained:
            self.retries.pop(eid,None);self.failures.pop(eid,None)
        await self.deliver_once()

    async def deliver_once(self):
        for item in await asyncio.to_thread(self.runtime.deliveries):
            delivery=await asyncio.to_thread(self.runtime.claim_delivery,item["message_id"],self.owner)
            if not delivery:continue
            eid=delivery["execution_id"]
            try:
                context=await asyncio.to_thread(self.runtime.context,eid)
                row=context["child"];name,client=self._client(row)
                if delivery["kind"]=="create":
                    await self._check(name,client)
                    auth=await asyncio.to_thread(self._authorization,eid)
                    if auth is None:
                        await asyncio.to_thread(self._revoke,eid,"PARENT_REVOKED")
                        await asyncio.to_thread(self.runtime.finish_delivery,delivery["message_id"],self.owner,error_code="PARENT_REVOKED",permanent=True)
                        continue
                    body=json.loads(delivery["payload_json"])
                    snapshot=await client.create_child(body,key=delivery["message_id"],**auth)
                    self.runtime._verify_identity(body,snapshot)
                    await asyncio.to_thread(self._apply_snapshot,snapshot)
                elif delivery["kind"]=="control":await client.control(json.loads(delivery["payload_json"]))
                else:
                    body=json.loads(delivery["payload_json"]);await client.ack(body["execution_id"],body["acked_seq"])
                await asyncio.to_thread(self.runtime.finish_delivery,delivery["message_id"],self.owner)
            except (ChildRuntimeConflict,EngineConflict,HarnessTransportError,httpx.HTTPError,ValueError) as exc:
                code=getattr(exc,"code","UPSTREAM_UNAVAILABLE")
                if getattr(exc,"status",None)==404 and code=="NOT_FOUND" and delivery["kind"] in {"control","ack"}:
                    if delivery["kind"]=="ack" or await asyncio.to_thread(self._mark_absent,eid):
                        await asyncio.to_thread(self.runtime.finish_delivery,delivery["message_id"],self.owner);continue
                permanent=code in _PERMANENT
                await asyncio.to_thread(self.runtime.finish_delivery,delivery["message_id"],self.owner,error_code=code,permanent=permanent)
                if permanent:await asyncio.to_thread(self._revoke,eid,code,"quarantined")

    async def _heartbeat(self,eid,client,wire,monitor):
        try:
            while not self.stopping:
                await asyncio.sleep(self.settings.heartbeat_seconds)
                row=await asyncio.to_thread(self.children.renew_control,eid,self.owner,wire["fencing_token"],60)
                auth=await asyncio.to_thread(self._authorization,eid)
                if auth is None:raise ChildRuntimeConflict("CHILD_AUTHORITY_REVOKED")
                body={"execution_id":eid,"lease_until":utc_millis(parse_timestamp(row["lease_until"])),
                      "goal_revision":row["goal_revision"],"plan_version":row["plan_version"]}
                await client.renew(body,key="child-renew:"+eid+":"+body["lease_until"],**auth)
        except asyncio.CancelledError:raise
        except Exception as exc:
            # Native can close successfully between our last event and renew;
            # its closed writer rejects renewal with LEASE_EXPIRED as well.
            # Collect the authenticated terminal proof before revoking. The
            # SQL receiver still rechecks current parent/task/deadline authority
            # and never promotes an expired or cancelled proposal to accepted.
            collected=False
            try:
                snapshot=await client.snapshot(eid)
                self.runtime._verify_identity(wire,snapshot)
                if snapshot["status"]=="closed":
                    collected=(await asyncio.to_thread(self._apply_snapshot,snapshot))["closed"]
            except asyncio.CancelledError:raise
            except Exception as recovery_error:
                log.debug("child heartbeat terminal recovery execution=%s code=%s",eid,getattr(recovery_error,"code","UPSTREAM_UNAVAILABLE"))
            try:
                if not collected:
                    # A quiet or unreachable writer must still lose authorization;
                    # provider requests of unknown outcome keep their accounting.
                    await asyncio.to_thread(self._revoke,eid,getattr(exc,"code","CHILD_HEARTBEAT_LOST"),"unknown" if isinstance(exc,httpx.HTTPError) else "cancelled")
            finally:
                # A database outage may prevent both proof collection and SQL
                # revocation. Do not leave a quiet SSE monitor holding a slot
                # after its heartbeat died. Existing caps expire normally;
                # the durable inventory retries after SQL is available again.
                monitor.cancel()

    async def monitor(self,eid):
        heartbeat=None
        try:
            context=await asyncio.to_thread(self.runtime.context,eid)
            row,state=context["child"],context["runtime"]
            if not row["parent_active"]:
                await asyncio.to_thread(self._revoke,eid,"PARENT_REVOKED")
                if state is None:return
            elif row["status"] in {"queued","preparing","accepted","running"}:
                row=await asyncio.to_thread(self.children.claim_for_control,eid,self.owner,60)
                if row is None:
                    latest=await asyncio.to_thread(self.runtime.context,eid)
                    current=latest["child"]
                    if not current["parent_active"]:await asyncio.to_thread(self._revoke,eid,"PARENT_REVOKED")
                    return
                if state is None:
                    await asyncio.to_thread(self.builder.prepare,eid,self.owner)
                    return  # Stable outbox create is delivered before monitoring.
            if state is None:return
            wire=json.loads(state["descriptor_json"])
            name,client=self._client(context["child"])
            await self._check(name,client)
            snapshot=await client.snapshot(eid)
            self.runtime._verify_identity(wire,snapshot)
            result=await asyncio.to_thread(self._apply_snapshot,snapshot)
            if result["closed"]:return
            if row["active"]:heartbeat=asyncio.create_task(self._heartbeat(eid,client,wire,asyncio.current_task()))
            cursor=result["acked_seq"]
            async for event in client.events(eid,cursor):
                if heartbeat is not None and heartbeat.done():
                    await heartbeat
                result=await asyncio.to_thread(self._apply_event,event)
                cursor=result["acked_seq"]
                if result.get("closed"):return
        except (ChildRuntimeConflict,EngineConflict,HarnessTransportError,ValueError) as exc:
            code=getattr(exc,"code","SCHEMA_INVALID")
            if code=="NOT_FOUND" and getattr(exc,"status",None)==404 and await asyncio.to_thread(self.runtime.create_pending,eid):
                # A descriptor is persisted before its create outbox reaches
                # Native. An authenticated initial 404 is normal until that
                # durable create is acknowledged; it is not an unknown model.
                return
            if code in {"EVENT_GAP","SNAPSHOT_REQUIRED"}:
                # The next bounded reconnect asks for an authoritative snapshot;
                # no model or tool is reissued by the Control process.
                raise HarnessTransportError(code,status=409) from exc
            if code in _PERMANENT:await asyncio.to_thread(self._revoke,eid,code,"quarantined")
            elif code in {"CHILD_AUTHORITY_REVOKED","CHILD_CONTROL_LEASE_LOST"}:await asyncio.to_thread(self._revoke,eid,code)
            raise
        finally:
            if heartbeat is not None:
                heartbeat.cancel();await asyncio.gather(heartbeat,return_exceptions=True)

    async def aclose(self):
        self.stopping=True
        tasks=list(self.monitors.values())
        for task in tasks:task.cancel()
        await asyncio.gather(*tasks,return_exceptions=True)
        if self.owns_clients:await asyncio.gather(*(client.aclose() for client in self.clients.values()),return_exceptions=True)
