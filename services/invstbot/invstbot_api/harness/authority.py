"""Read live product authority for private request authentication.

This is a preflight snapshot, not a lease or a replacement for the Gateway's
fenced transaction immediately before admitting an external action. Async
handlers must offload this synchronous resolver to a thread. No module-level
connection or runtime configuration is created here.
"""
from __future__ import annotations

from .security import ExecutionGrant


def resolve_execution(conn, execution_id: str) -> ExecutionGrant | None:
    from app.mybot_harness_binding import binding_schema_ready
    from app.time_semantics import parse_timestamp

    if not binding_schema_ready(conn):
        return None
    # One statement gives one consistent live state; execution.status and its
    # lease mirror alone cannot authorize a cancelled or re-claimed WorkTurn.
    row = conn.execute("""
SELECT e.*, p.runtime_backend AS pinned_backend,
 p.runtime_version AS pinned_runtime, p.protocol_version AS pinned_protocol,
 p.billing_owner AS pinned_billing,
 t.goal_revision AS current_goal_revision, t.active_plan_version AS current_plan_version,
 t.fencing_token AS current_fence, t.execution_owner AS current_owner,
 t.phase AS current_phase, t.outcome AS current_outcome,
 t.lease_until AS current_lease, t.expires_at AS absolute_expiry,
 r.status AS run_status, r.execution_owner AS run_owner,
 r.execution_lease_until AS run_lease,
 b.enabled AS bot_enabled, u.enabled AS user_enabled
FROM invstbot_harness_binding e
JOIN invstbot_harness_run p ON p.run_id=e.run_id AND p.user_id=e.user_id AND p.bot_id=e.bot_id
JOIN mybot_turn_state t ON t.run_id=e.run_id AND t.user_id=e.user_id AND t.bot_id=e.bot_id
JOIN mybot_run r ON r.id=e.run_id AND r.user_id=e.user_id AND r.bot_id=e.bot_id
JOIN mybot b ON b.id=e.bot_id AND b.user_id=e.user_id
JOIN user u ON u.id=e.user_id
WHERE e.execution_id=?
""", (str(execution_id),)).fetchone()
    if row is None:
        from .children import ChildStore
        if ChildStore.get(conn,execution_id) is None:return None
        child=ChildStore.guard(conn,execution_id,locking=False,require_active=False)
        return ExecutionGrant(child["identity"],child["effective_lease_epoch"],child["active"],"agim")
    row = dict(row)
    identity = {key: str(row[key]) for key in (
        "user_id", "bot_id", "run_id", "execution_id", "session_id", "execution_owner",
        "capabilities_ref", "policy_ref", "limits_ref",
    )}
    identity.update(fencing_token=int(row["current_fence"]),
                    goal_revision=int(row["current_goal_revision"]),
                    plan_version=int(row["current_plan_version"]))
    leases = [parse_timestamp(row[key]) for key in
              ("lease_until", "current_lease", "run_lease", "absolute_expiry")]
    lease_until = min(value.timestamp() for value in leases) if all(leases) else 0.0
    active = (
        row["pinned_backend"] == row["runtime_backend"] == "agim"
        and row["pinned_runtime"] == row["runtime_version"]
        and row["pinned_protocol"] == row["protocol_version"]
        and row["pinned_billing"] == row["billing_owner"] == "model_proxy_attempt_v1"
        and row["current_owner"] == row["execution_owner"] == row["run_owner"]
        and int(row["current_fence"]) == int(row["fencing_token"])
        and row["run_status"] == "running"
        and row["current_phase"] in {"planning", "running", "finalizing"}
        and row["current_outcome"] is None
        and row["status"] in {"accepted", "running"}
        and row["bot_enabled"] == 1 and row["user_enabled"] == 1
    )
    from .store import _private_microapp
    if _private_microapp(conn,row['run_id']):
        from .microapp_store import guard_micro_domain
        domain=guard_micro_domain(conn,row['run_id'],locking=False,require_active=False)
        active=active and domain['active']
        if domain['session']:
            product_leases=[parse_timestamp(domain['session'][key]) for key in ('lease_expires_at','deadline')]
            lease_until=min(lease_until,*(value.timestamp() for value in product_leases)) if all(product_leases) else 0.0
    return ExecutionGrant(identity, lease_until, active, row["pinned_backend"])
