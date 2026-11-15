"""Platform-owned engine pins and execution bindings (explicit migration only).

No Agim process writes these tables. A run's backend, runtime and billing owner
are immutable; execution attempts have independent historical identities. The
legacy lifecycle uses this module even when new Agim admission is disabled.
"""
from __future__ import annotations

import re
import threading
import uuid

from . import config
from .db import OperationalError, table_columns, transaction_scope, _is_mysql_conn
from .time_semantics import format_utc_storage

RUN_TABLE = "invstbot_harness_run"
EXECUTION_TABLE = "invstbot_harness_binding"
_RUN_COLUMNS = frozenset({"run_id", "user_id", "bot_id", "runtime_backend", "runtime_version",
                          "protocol_version", "billing_owner", "created_at"})
_EXEC_COLUMNS = frozenset({"execution_id", "run_id", "user_id", "bot_id", "runtime_backend",
    "runtime_version", "protocol_version", "billing_owner", "execution_owner", "fencing_token",
    "session_id", "instance_id", "lease_until", "status", "checkpoint_id", "event_seq",
    "capabilities_ref", "policy_ref", "limits_ref", "created_at", "updated_at"})
_READY: set[tuple] = set()
_READY_LOCK = threading.Lock()


class HarnessBindingError(ValueError):
    pass


def harness_binding_schema(mysql=False):
    """DDL for the deployment migration and isolated tests; never run on boot."""
    tail = " ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci" if mysql else ""
    active_index = ", KEY idx_harness_active(runtime_backend,status,run_id,fencing_token), KEY idx_harness_bot_active(user_id,bot_id,status)" if mysql else ""
    sql = f"""
CREATE TABLE IF NOT EXISTS {RUN_TABLE} (
 run_id BIGINT PRIMARY KEY, user_id BIGINT NOT NULL, bot_id BIGINT NOT NULL,
 runtime_backend VARCHAR(24) NOT NULL, runtime_version VARCHAR(128) NOT NULL,
 protocol_version INTEGER NOT NULL, billing_owner VARCHAR(48) NOT NULL,
 created_at VARCHAR(40) NOT NULL
){tail};
CREATE TABLE IF NOT EXISTS {EXECUTION_TABLE} (
 execution_id VARCHAR(128) PRIMARY KEY, run_id BIGINT NOT NULL, user_id BIGINT NOT NULL,
 bot_id BIGINT NOT NULL, runtime_backend VARCHAR(24) NOT NULL,
 runtime_version VARCHAR(128) NOT NULL, protocol_version INTEGER NOT NULL,
 billing_owner VARCHAR(48) NOT NULL, execution_owner VARCHAR(64) NOT NULL,
 fencing_token BIGINT NOT NULL, session_id VARCHAR(128) NOT NULL,
 instance_id VARCHAR(128) NOT NULL, lease_until VARCHAR(40) NOT NULL,
 capabilities_ref VARCHAR(128) NOT NULL, policy_ref VARCHAR(128) NOT NULL,
 limits_ref VARCHAR(128) NOT NULL,
 status VARCHAR(24) NOT NULL, checkpoint_id VARCHAR(128) NULL, event_seq BIGINT NOT NULL,
 created_at VARCHAR(40) NOT NULL, updated_at VARCHAR(40) NOT NULL,
 UNIQUE (run_id,fencing_token){active_index}
){tail};
"""
    if not mysql:
        sql+="CREATE INDEX IF NOT EXISTS idx_harness_active ON invstbot_harness_binding(runtime_backend,status,run_id,fencing_token);\n"
        sql+="CREATE INDEX IF NOT EXISTS idx_harness_bot_active ON invstbot_harness_binding(user_id,bot_id,status);\n"
    return sql


def clear_schema_cache():
    """Deployment/test hook after switching database identity or migrations."""
    with _READY_LOCK:
        _READY.clear()


def _database_identity(conn):
    if _is_mysql_conn(conn):
        return ("mysql", config.MYFUND_DB_HOST, config.MYFUND_DB_PORT,
                config.MYFUND_DB_NAME, config.MYFUND_DB_USER)
    # Use the actual connection, not global DB_PATH: callers can inject a
    # disposable database and it must not reuse another database's schema cache.
    databases = conn.execute("PRAGMA database_list").fetchall()
    path = next((str(row[2]) for row in databases if row[1] == "main"), "")
    return ("sqlite", path) if path else ("sqlite-memory", id(conn))


def binding_schema_ready(conn):
    key = _database_identity(conn)
    with _READY_LOCK:
        if key in _READY:
            return True
    run_columns = _visible_columns(conn, RUN_TABLE, _RUN_COLUMNS)
    execution_columns = _visible_columns(conn, EXECUTION_TABLE, _EXEC_COLUMNS)
    if not run_columns and not execution_columns:
        # Only explicit absence is a legacy database. DB/auth failures propagate.
        # Do not cache a negative result: a migrated live process must see pins.
        return False
    if not _RUN_COLUMNS <= run_columns or not _EXEC_COLUMNS <= execution_columns:
        raise HarnessBindingError("Harness binding migration is incomplete")
    with _READY_LOCK:
        _READY.add(key)
    return True


def _visible_columns(conn, table, required):
    if not _is_mysql_conn(conn):
        return table_columns(conn, table)
    # information_schema silently hides tables without privileges. Prove actual
    # SELECT permission; only MySQL's explicit unknown-table code is absence.
    try:
        conn.execute(f"SELECT {','.join(sorted(required))} FROM {table} LIMIT 0")
    except OperationalError as exc:
        code = exc.args[0] if exc.args else None
        if code == 1146:
            return set()
        if code == 1054:
            raise HarnessBindingError("Harness binding migration is incomplete") from exc
        raise
    return set(required)


def get_run_binding(conn, run_id, *, locking=False):
    if not binding_schema_ready(conn):
        return None
    suffix = " FOR UPDATE" if locking and _is_mysql_conn(conn) else ""
    row = conn.execute(f"SELECT * FROM {RUN_TABLE} WHERE run_id=?" + suffix, (int(run_id),)).fetchone()
    return dict(row) if row is not None else None


def get_execution_binding(conn, execution_id, *, locking=False):
    if not binding_schema_ready(conn):
        return None
    suffix = " FOR UPDATE" if locking and _is_mysql_conn(conn) else ""
    row = conn.execute(f"SELECT * FROM {EXECUTION_TABLE} WHERE execution_id=?" + suffix, (str(execution_id),)).fetchone()
    return dict(row) if row is not None else None


def legacy_run_predicate(conn, run_column):
    """A SQL exclusion used before LIMIT, never a post-filter that starves heads."""
    if not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9]*(?:\.[A-Za-z_][A-Za-z_0-9]*)?", run_column):
        raise ValueError("Invalid internal run column")
    if not binding_schema_ready(conn):
        return "1=1"
    # Unknown backend values are protected as well, rather than dispatched by
    # the legacy runner. This predicate is deliberately independent of flags.
    # HEX is supported by both databases and preserves case/trailing bytes even
    # under MySQL's case-insensitive, trailing-space-insensitive collation.
    return (f"NOT EXISTS (SELECT 1 FROM {RUN_TABLE} harness_pin "
            f"WHERE harness_pin.run_id={run_column} AND HEX(harness_pin.runtime_backend)<>'6C6567616379')")


def is_legacy_run(conn, run_id, *, locking=False):
    pin = get_run_binding(conn, run_id, locking=locking)
    return pin is None or pin["runtime_backend"] == "legacy"


def renew_execution_lease(conn, uid, bid, rid, owner, fence, lease_until):
    """Refresh the mirror in the same transaction as the platform lease."""
    if not binding_schema_ready(conn):
        return
    conn.execute(f"UPDATE {EXECUTION_TABLE} SET lease_until=?,updated_at=? "
        "WHERE run_id=? AND user_id=? AND bot_id=? AND execution_owner=? AND fencing_token=? "
        "AND runtime_backend='agim' AND status IN ('accepted','running')",
        (lease_until, format_utc_storage(), rid, uid, bid, owner, fence))


def _bounded(value, name, limit=128):
    if not isinstance(value, str):
        raise HarnessBindingError(f"Invalid {name}")
    if not value or len(value) > limit or value.strip() != value or any(ord(c) < 32 for c in value):
        raise HarnessBindingError(f"Invalid {name}")
    return value


def _identifier(value, name, limit=128):
    value = _bounded(value, name, limit)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:-]*", value):
        raise HarnessBindingError(f"Invalid {name}")
    return value


def pin_run(user_id, bot_id, run_id, *, runtime_backend, runtime_version, protocol_version,
            billing_owner):
    """Pin only before execution; shared Bot -> run -> turn locking closes races."""
    from .mybot_turn_store import _owned, _suffix

    if runtime_backend not in {"legacy", "agim"}:
        raise HarnessBindingError("Unknown runtime backend")
    runtime_version = _bounded(runtime_version, "runtime_version")
    expected_billing = "model_proxy_attempt_v1" if runtime_backend == "agim" else "legacy_turn_v1"
    if billing_owner != expected_billing:
        raise HarnessBindingError("Billing owner does not match runtime backend")
    if isinstance(protocol_version, bool) or not isinstance(protocol_version, int) or protocol_version < (1 if runtime_backend == "agim" else 0):
        raise HarnessBindingError("Invalid protocol version")
    with transaction_scope() as conn:
        if not binding_schema_ready(conn):
            raise HarnessBindingError("Harness binding migration is required before admission")
        run = _owned(conn, int(user_id), int(bot_id), int(run_id), locking=True)
        state = conn.execute("SELECT * FROM mybot_turn_state WHERE run_id=?" + _suffix(conn), (int(run_id),)).fetchone()
        existing = get_run_binding(conn, run_id, locking=True)
        expected = dict(user_id=int(user_id), bot_id=int(bot_id), runtime_backend=runtime_backend,
                        runtime_version=runtime_version, protocol_version=protocol_version, billing_owner=billing_owner)
        if existing is not None:
            if any(existing[key] != value for key, value in expected.items()):
                raise HarnessBindingError("Run engine and billing pin are immutable")
            return existing
        if (run["status"] not in {"running", "queued"} or run.get("execution_owner")
                or (state and (state["phase"] != "queued" or int(state["execution_attempt"]) != 0))):
            raise HarnessBindingError("Cannot replace an executing or previously executed run")
        now = format_utc_storage()
        conn.execute(f"INSERT INTO {RUN_TABLE}(run_id,user_id,bot_id,runtime_backend,runtime_version,protocol_version,billing_owner,created_at) VALUES(?,?,?,?,?,?,?,?)",
            (int(run_id), int(user_id), int(bot_id), runtime_backend, runtime_version, protocol_version, billing_owner, now))
        return get_run_binding(conn, run_id)


def bind_execution(user_id, bot_id, run_id, *, execution_id, execution_owner, fencing_token,
                   session_id, instance_id, capabilities_ref, policy_ref, limits_ref):
    """Record one remote execution after the platform has claimed its WorkTurn."""
    from .mybot_turn_store import _guard

    execution_id = _identifier(execution_id, "execution_id")
    try:
        if str(uuid.UUID(execution_id)) != execution_id:
            raise ValueError("noncanonical")
    except ValueError:
        raise HarnessBindingError("Invalid execution_id UUID") from None
    session_id = _identifier(session_id, "session_id")
    instance_id = _identifier(instance_id, "instance_id")
    execution_owner = _identifier(execution_owner, "execution_owner", 64)
    refs = {key: _identifier(value, key) for key, value in {
        "capabilities_ref": capabilities_ref, "policy_ref": policy_ref, "limits_ref": limits_ref}.items()}
    with transaction_scope() as conn:
        state = _guard(conn, int(user_id), int(bot_id), int(run_id), execution_owner, int(fencing_token))
        pin = get_run_binding(conn, run_id, locking=True)
        if pin is None or pin["runtime_backend"] != "agim":
            raise HarnessBindingError("Remote execution requires a pinned Agim run")
        fields = {k: pin[k] for k in ("run_id", "user_id", "bot_id", "runtime_backend", "runtime_version", "protocol_version", "billing_owner")}
        fields.update(execution_id=execution_id, execution_owner=execution_owner,
                      fencing_token=int(fencing_token), session_id=session_id, instance_id=instance_id)
        fields.update(refs)
        existing = get_execution_binding(conn, execution_id, locking=True)
        if existing is not None:
            if any(existing[key] != value for key, value in fields.items()):
                raise HarnessBindingError("Execution identity is immutable")
            return existing
        now = format_utc_storage()
        fields.update(lease_until=state["lease_until"], status="accepted", checkpoint_id=None,
                      event_seq=0, created_at=now, updated_at=now)
        conn.execute(f"INSERT INTO {EXECUTION_TABLE}({','.join(fields)}) VALUES({','.join('?' for _ in fields)})", tuple(fields.values()))
        return get_execution_binding(conn, execution_id)
