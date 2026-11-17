"""Authority is current SQL state, never an execution's accepted mirror."""
from __future__ import annotations

import sys
import time
from pathlib import Path
from uuid import uuid4

import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives import serialization

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "services/invstbot"))
sys.path.insert(0, str(ROOT / "services/invstbot"))
from app import config  # noqa: E402
from app.db import get_conn  # noqa: E402
from app.mybot_harness_binding import (bind_execution, clear_schema_cache, harness_binding_schema, pin_run)  # noqa: E402
from app.mybot_turn_schema import turn_schema  # noqa: E402
from app.mybot_turn_store import claim_turn, ensure_turn, renew_turn  # noqa: E402
from invstbot_api.harness.authority import resolve_execution  # noqa: E402
from invstbot_api.harness.security import (  # noqa: E402
    EXECUTION_TOKEN_TYPE, SERVICE_TOKEN_TYPE, InternalAuthenticator, InternalAuthError,
    ServiceTrust, TLSClientIdentity, TrustConfig,
)


def _public(key):
    return key.public_key().public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)


@pytest.fixture
def live_authority(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "DB_ENGINE", "sqlite")
    monkeypatch.setattr(config, "DB_PATH", str(tmp_path / "authority.db"))
    clear_schema_cache()
    with get_conn() as conn:
        conn.executescript("""
CREATE TABLE user(id INTEGER PRIMARY KEY,enabled INTEGER DEFAULT 1);
CREATE TABLE mybot(id INTEGER PRIMARY KEY,user_id INTEGER,enabled INTEGER DEFAULT 1);
CREATE TABLE mybot_run(id INTEGER PRIMARY KEY,user_id INTEGER,bot_id INTEGER,status TEXT,
 user_message TEXT,answer TEXT,error TEXT,execution_owner TEXT,execution_lease_until TEXT,
 origin TEXT,created_at TEXT,finished_at TEXT);
INSERT INTO user(id) VALUES(17);
INSERT INTO mybot(id,user_id) VALUES(23,17);
INSERT INTO mybot_run(id,user_id,bot_id,status,user_message,created_at)
 VALUES(901,17,23,'running','research',strftime('%Y-%m-%d %H:%M:%S','now'));
""" + turn_schema() + harness_binding_schema())
    ensure_turn(17, 23, 901, text="research")
    pin_run(17, 23, 901, runtime_backend="agim", runtime_version="agim-test-1",
            protocol_version=1, billing_owner="model_proxy_attempt_v1")
    lease = claim_turn(17, 23, 901, owner="control-7", runtime_backend="agim")
    eid = str(uuid4())
    bind_execution(17, 23, 901, execution_id=eid, execution_owner="control-7",
                   fencing_token=lease["fencing_token"], session_id="session-17-23",
                   instance_id="shard-1", capabilities_ref="caps-42", policy_ref="policy-2",
                   limits_ref="limits-901")
    sk, ek = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    trust = TrustConfig("gateway", "service-test", "execution-test", {
        "agim-harness": ServiceTrust({"s1": _public(sk)}, frozenset({"a" * 64}), frozenset({"tools:call"}))
    }, {"e1": _public(ek)})
    auth = InternalAuthenticator(trust)
    with get_conn() as conn:
        initial = resolve_execution(conn, eid)
    now = int(time.time())
    common = {"iat": now, "nbf": now, "exp": now + 60, "aud": "gateway", "sub": "agim-harness"}
    service = jwt.encode({**common, "iss": "service-test", "jti": "s1", "scopes": ["tools:call"]},
                         sk, algorithm="EdDSA", headers={"kid": "s1", "typ": SERVICE_TOKEN_TYPE})
    execution = jwt.encode({**common, **initial.identity, "iss": "execution-test", "jti": "e1"},
                           ek, algorithm="EdDSA", headers={"kid": "e1", "typ": EXECUTION_TOKEN_TYPE})

    def current(execution_id):
        with get_conn() as conn:
            return resolve_execution(conn, execution_id)

    def authorize():
        return auth.authorize_execution(service, execution, tls_peer=TLSClientIdentity("a" * 64),
                                        required_scope="tools:call", allowed_services=frozenset({"agim-harness"}),
                                        resolve=current)
    yield eid, current, authorize
    clear_schema_cache()


def test_sql_authority_accepts_matching_live_lease_and_persistent_refs(live_authority):
    eid, current, authorize = live_authority
    assert current(eid).active
    assert authorize().claims["policy_ref"] == "policy-2"
    assert current(str(uuid4())) is None


@pytest.mark.parametrize("sql", [
    "UPDATE mybot_run SET status='cancelled' WHERE id=901",
    "UPDATE mybot_run SET execution_owner='replacement' WHERE id=901",
    "UPDATE mybot_turn_state SET phase='paused' WHERE run_id=901",
    "UPDATE mybot_turn_state SET phase='waiting_user' WHERE run_id=901",
    "UPDATE mybot_turn_state SET fencing_token=fencing_token+1 WHERE run_id=901",
    "UPDATE mybot SET enabled=0 WHERE id=23",
    "UPDATE user SET enabled=0 WHERE id=17",
    "UPDATE invstbot_harness_binding SET status='closed' WHERE run_id=901",
    "UPDATE invstbot_harness_run SET runtime_version='other-build' WHERE run_id=901",
])
def test_old_accepted_binding_cannot_override_live_product_revocation(live_authority, sql):
    eid, current, authorize = live_authority
    assert authorize().claims["run_id"] == "901"
    with get_conn() as conn:
        conn.execute(sql)
    assert not current(eid).active
    with pytest.raises(InternalAuthError) as exc:
        authorize()
    assert exc.value.status == 409


@pytest.mark.parametrize("sql", [
    "UPDATE mybot_turn_state SET lease_until='2020-01-01 00:00:00' WHERE run_id=901",
    "UPDATE mybot_run SET execution_lease_until='2020-01-01 00:00:00' WHERE id=901",
    "UPDATE mybot_turn_state SET expires_at='2020-01-01 00:00:00' WHERE run_id=901",
    "UPDATE invstbot_harness_binding SET lease_until='invalid' WHERE run_id=901",
])
def test_every_live_lease_and_absolute_expiry_must_allow_io(live_authority, sql):
    _, _, authorize = live_authority
    with get_conn() as conn:
        conn.execute(sql)
    with pytest.raises(InternalAuthError) as exc:
        authorize()
    assert exc.value.code == "LEASE_EXPIRED"


def test_new_plan_requires_refreshed_execution_claims(live_authority):
    _, _, authorize = live_authority
    with get_conn() as conn:
        conn.execute("UPDATE mybot_turn_state SET active_plan_version=active_plan_version+1 WHERE run_id=901")
    with pytest.raises(InternalAuthError) as exc:
        authorize()
    assert exc.value.code == "STALE_FENCE"


def test_database_failure_is_not_treated_as_legacy_or_authorized(live_authority):
    _, _, authorize = live_authority
    with get_conn() as conn:
        conn.execute("DROP TABLE mybot_turn_state")
    with pytest.raises(InternalAuthError) as exc:
        authorize()
    assert exc.value.code == "AUTHORITY_UNAVAILABLE"
    assert exc.value.status == 503


def test_platform_heartbeat_extends_all_authority_lease_mirrors(live_authority):
    from datetime import datetime, timezone
    eid, current, authorize = live_authority
    short_epoch = time.time() + 30
    short = datetime.fromtimestamp(short_epoch, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    with get_conn() as conn:
        conn.execute("UPDATE mybot_turn_state SET lease_until=? WHERE run_id=901", (short,))
        conn.execute("UPDATE mybot_run SET execution_lease_until=? WHERE id=901", (short,))
        conn.execute("UPDATE invstbot_harness_binding SET lease_until=? WHERE run_id=901", (short,))
    grant = current(eid)
    renew_turn(17, 23, 901, grant.identity["execution_owner"], grant.identity["fencing_token"], 300)
    assert current(eid).lease_until_epoch > short_epoch + 200
    assert authorize().claims["execution_id"] == eid


def test_authorized_lease_budget_posting_cancel_and_late_usage_form_one_chain(live_authority):
    """Actual pins/claims/bindings, not fixture rows bypassing engine admission."""
    from app import mybot_billing, points
    from app.mybot_turn_budget import TurnBudgetLimits
    from app.mybot_turn_controller import TurnController
    from app.mybot_turn_store import control_turn
    from invstbot_api.agent_gateway.ledger import ModelAttemptLedger
    from invstbot_api.agent_gateway.ledger_schema import sqlite_ledger_schema

    eid, _, authorize = live_authority
    accepted = authorize()
    with get_conn() as conn:
        conn.executescript("""
CREATE TABLE user_point_account(user_id INTEGER PRIMARY KEY,balance INTEGER NOT NULL,
 reserved INTEGER NOT NULL DEFAULT 0,total_granted INTEGER NOT NULL DEFAULT 0,updated_at TEXT);
CREATE TABLE user_point_transaction(id INTEGER PRIMARY KEY AUTOINCREMENT,
 user_id INTEGER REFERENCES user(id),delta INTEGER,type TEXT,model_key TEXT,
 tokens_input INTEGER,tokens_output INTEGER,points INTEGER,ref_id TEXT,note TEXT,created_at TEXT,
 UNIQUE(user_id,type,ref_id));
CREATE TABLE pending_point_charge(ref_id TEXT PRIMARY KEY,user_id INTEGER,kind TEXT,
 run_id INTEGER,payload TEXT,created_at TEXT);
CREATE TABLE model(key TEXT PRIMARY KEY,price_per_1k_input REAL,price_per_1k_output REAL);
CREATE TABLE automation_config(id INTEGER PRIMARY KEY,payload TEXT,updated_by INTEGER,updated_at TEXT);
INSERT INTO user_point_account(user_id,balance) VALUES(17,10000);
INSERT INTO model VALUES('synthetic',2000,0);
""" + sqlite_ledger_schema())
    claims = accepted.claims
    ctrl = TurnController(17, 23, 901, claims["execution_owner"], claims["fencing_token"])
    ledger = ModelAttemptLedger()
    limits = TurnBudgetLimits(input_tokens=10000, output_tokens=5000, final_input_tokens=100,
                             final_output_tokens=500, active_seconds=900, final_seconds=90)

    def reserve(attempt):
        return ledger.reserve(ctrl, http_attempt_id=attempt, model_step_id="step-" + attempt,
                              model_call_id="call-" + attempt, execution_id=eid,
                              request_sha256="a" * 64, model_key="synthetic", input_tokens=100,
                              max_output_tokens=50, final_input_tokens=100, limits=limits)

    reserve("http-first")
    assert ledger.begin_send(ctrl, "http-first")
    assert not ledger.begin_send(ctrl, "http-first")
    receipt = dict(input_tokens=80, output_tokens=10, cached_input_tokens=0,
                   receipt_sha256="b" * 64, provider_request_id="synthetic-first")
    ledger.settle("http-first", **receipt)
    ledger.settle("http-first", **receipt)
    assert ledger.run_summary(17, 23, 901)["settled_points"] == 80
    assert not mybot_billing.charge_local_turn(17, "synthetic", object(), 901)
    reserve("http-late")
    assert ledger.begin_send(ctrl, "http-late")
    control_turn(17, 23, 901, "cancel", expected_plan_version=claims["plan_version"],
                 client_request_id="cancel-integration")
    with pytest.raises(InternalAuthError):
        authorize()
    ledger.mark_unknown("http-late")
    assert ledger.release_final_hold(17, 23, 901) == 100
    with get_conn() as conn:
        assert conn.execute("SELECT reserved FROM user_point_account WHERE user_id=17").fetchone()[0] == 100
    ledger.settle("http-late", input_tokens=20, output_tokens=0, cached_input_tokens=0,
                  receipt_sha256="c" * 64, provider_request_id="synthetic-late")
    with get_conn() as conn:
        assert conn.execute("SELECT status FROM mybot_run WHERE id=901").fetchone()[0] == "cancelled"
        assert tuple(conn.execute("SELECT balance,reserved FROM user_point_account WHERE user_id=17").fetchone()) == (9900, 0)
        assert conn.execute("SELECT COUNT(*) FROM user_point_transaction WHERE user_id=17").fetchone()[0] == 2
        assert points.get_user_point_summary(conn, 17)["total_consumed"] == 100
