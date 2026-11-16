"""Durable model-attempt admission and platform-points settlement.

This is a synchronous repository, not an HTTP endpoint. Call from a worker
thread with trusted, authenticated platform identities and normalized provider
receipts; runtime self-reported usage must never enter ``settle`` directly.
No DDL, provider I/O, process-local reservations, or second user balance lives
here. Migrations must be applied before enabling the new runtime.
"""
from __future__ import annotations

import copy
import hashlib
import json
import math
import re
import sqlite3
import time
from functools import wraps

from app import config, points
from app.db import get_conn, transaction_scope, _is_mysql_conn, _TRANSACTION_CONNECTION
from app.mybot_harness_binding import get_run_binding, get_execution_binding
from app.mybot_turn_budget import TurnBudget, TurnBudgetLimits, TurnBudgetExceeded
from app.mybot_turn_store import _owned, _state
from app.orchestration_core import billable_input_tokens
from app.time_semantics import format_utc_storage, parse_timestamp, utc_now

BILLING_OWNER = "model_proxy_attempt_v1"
STAGES = frozenset({"planner", "main", "context_compaction", "vision", "humanizer", "history_summary", "child", "final"})
_HEX = re.compile(r"[a-f0-9]{64}\Z")
_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}\Z")


class LedgerConflict(ValueError):
    """Immutable identity, receipt, or send-state conflict. Never auto-retry."""


def _transaction_retry(fn):
    """Replay complete owned DB-only transactions, never a single SQL statement."""
    @wraps(fn)
    def call(*args, **kwargs):
        if _TRANSACTION_CONNECTION.get() is not None:
            # The caller owns rollback/commit; do not retry a borrowed unit.
            return fn(*args, **kwargs)
        for attempt in range(5):
            try:
                return fn(*args, **kwargs)
            except sqlite3.OperationalError as exc:
                code = exc.args[0] if exc.args else None
                # 1020 is MariaDB's concurrent-record retry; 1205/1213 are
                # MySQL lock timeout/deadlock. Every method is DB-only and
                # idempotent, and transaction_scope has already rolled back.
                if code not in {1020, 1205, 1213} or attempt == 4:
                    raise
                time.sleep(0.02 * (2 ** attempt))
    return call


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _identifier(value):
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise ValueError("invalid bounded identifier")
    return value


def _model_key(value):
    # Model catalog keys are bounded strings, not wire IDs; e.g. a valid
    # provider/model alias can contain a slash or other printable characters.
    if (not isinstance(value, str) or not value or len(value) > 64
            or value.strip() != value or any(ord(c) < 32 for c in value)):
        raise ValueError("resolve model alias to the platform's <=64 character billing key")
    return value


def _count(value):
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise ValueError("usage/limits must be non-negative integers")
    return value


def _hash(value):
    if not isinstance(value, str) or not _HEX.fullmatch(value):
        raise ValueError("expected lowercase SHA-256")
    return value


def configured_limits():
    """Same production binding as mybot_turn_context, not class test defaults."""
    return TurnBudgetLimits(**{name: getattr(config, setting) for name, setting in {
        "active_seconds": "MYBOT_WORK_TURN_ACTIVE_SECONDS", "final_seconds": "MYBOT_WORK_TURN_FINAL_SECONDS",
        "input_tokens": "MYBOT_WORK_TURN_INPUT_TOKENS", "output_tokens": "MYBOT_WORK_TURN_OUTPUT_TOKENS",
        "model_steps": "MYBOT_WORK_TURN_MODEL_STEPS", "api_attempts": "MYBOT_WORK_TURN_API_ATTEMPTS",
        "tool_calls": "MYBOT_WORK_TURN_TOOL_CALLS", "parallel_reads": "MYBOT_WORK_TURN_PARALLEL_READS",
        "expires_seconds": "MYBOT_WORK_TURN_EXPIRES_SECONDS",
    }.items()}, final_input_tokens=32000, final_output_tokens=12000)


class _BudgetView:
    """Pure request projection while the SQL root and account locks are held."""
    def __init__(self, state, fence):
        self.state, self.fencing_token = state, fence

    def budget_mutate(self, callback):
        return callback(self.state)


def _save_budget(conn, run_id, value):
    raw = _json(value)
    if len(raw.encode()) > 2_000_000:
        raise LedgerConflict("root budget record exceeds its storage bound")
    conn.execute("UPDATE mybot_turn_state SET budget_json=?,updated_at=? WHERE run_id=?",
                 (raw, format_utc_storage(), run_id))


def _assert_byok(conn, model_key, user_id):
    from app.user_llm_keys import is_byok_model_key, parse_byok_key
    if not is_byok_model_key(model_key):
        return
    parsed = parse_byok_key(model_key)
    if not parsed or parsed[0] != user_id:
        raise LedgerConflict("BYOK model signature/owner mismatch")
    row = conn.execute("SELECT m.id FROM user_llm_model m JOIN user_llm_provider p "
        "ON p.id=m.provider_id AND p.user_id=m.user_id "
        "WHERE m.id=? AND m.user_id=? AND m.enabled=1", (parsed[1], user_id)).fetchone()
    if row is None:
        raise LedgerConflict("BYOK model was removed or disabled")


def _pricing(conn, model_key, user_id):
    # Reuse the existing catalog, cache discount, unit and rounding exactly.
    _assert_byok(conn, model_key, user_id)
    from app.user_llm_keys import is_byok_model_key
    if is_byok_model_key(model_key):
        inp, out = 0.0, 0.0
    else:
        # Unlike the legacy helper, DB/permission/migration failures must not
        # silently freeze a default price. Only an actual missing catalog row
        # or malformed individual value uses its established fallback.
        row = conn.execute("SELECT price_per_1k_input,price_per_1k_output FROM model WHERE `key`=?", (model_key,)).fetchone()
        def valid(value, fallback):
            try:
                number = float(value)
            except (TypeError, ValueError):
                return fallback
            return number if math.isfinite(number) and number >= 0 else fallback
        inp = valid(row["price_per_1k_input"], points.DEFAULT_INPUT_PRICE) if row else points.DEFAULT_INPUT_PRICE
        out = valid(row["price_per_1k_output"], points.DEFAULT_OUTPUT_PRICE) if row else points.DEFAULT_OUTPUT_PRICE
    value = {"model_key": model_key, "input_price": inp, "output_price": out,
             "cache_discount_percent": points._configured_cache_discount_percent(),
             "tokens_per_unit": points.TOKENS_PER_PRICE_UNIT,
             "rounding_basis": "run_model_price_cumulative_python_round_marginal_v1"}
    value["version"] = "points:" + hashlib.sha256(_json(value).encode()).hexdigest()
    return value


def validate_frozen_pricing(snapshot, model_key):
    """Validate a server-stored immutable pricebook, never runtime JSON."""
    keys={"model_key","input_price","output_price","cache_discount_percent","tokens_per_unit","rounding_basis","version"}
    if not isinstance(snapshot,dict) or set(snapshot)!=keys or snapshot["model_key"]!=model_key:
        raise LedgerConflict("invalid frozen pricing identity")
    basis={k:v for k,v in snapshot.items() if k!="version"}
    if (snapshot["version"]!="points:"+hashlib.sha256(_json(basis).encode()).hexdigest()
            or snapshot["tokens_per_unit"]!=points.TOKENS_PER_PRICE_UNIT
            or snapshot["rounding_basis"]!="run_model_price_cumulative_python_round_marginal_v1"):
        raise LedgerConflict("invalid frozen pricing integrity")
    for key in ("input_price","output_price","cache_discount_percent"):
        value=snapshot[key]
        if isinstance(value,bool) or not isinstance(value,(int,float)) or not math.isfinite(value) or value<0:
            raise LedgerConflict("invalid frozen pricing values")
    if snapshot["cache_discount_percent"]>100:raise LedgerConflict("invalid cache discount")
    from app.user_llm_keys import is_byok_model_key
    if is_byok_model_key(model_key) and (snapshot["input_price"] or snapshot["output_price"]):
        raise LedgerConflict("BYOK pricing must preserve original zero charge")
    return copy.deepcopy(snapshot)


def _active_execution(conn, controller, execution_id):
    child_id=getattr(controller,"_harness_child_execution_id",None)
    if child_id:
        from invstbot_api.harness.children import ChildStore
        if execution_id!=child_id:raise LedgerConflict("child execution changed")
        child=ChildStore.guard(conn,execution_id)
        if (child["parent_execution_owner"],child["parent_fencing_token"],child["run_id"])!=(controller.owner,controller.fencing_token,controller.run_id):
            raise LedgerConflict("child parent identity changed")
        return child
    binding = get_run_binding(conn, controller.run_id, locking=True)
    execution = get_execution_binding(conn, execution_id, locking=True)
    lease = parse_timestamp(execution["lease_until"]) if execution else None
    if (not binding or not execution or binding["billing_owner"] != BILLING_OWNER
            or binding["runtime_backend"] != "agim" or execution["runtime_backend"] != "agim"
            or (int(binding["user_id"]), int(binding["bot_id"])) != (controller.user_id, controller.bot_id)
            or any(execution[k] != binding[k] for k in ("runtime_version", "protocol_version", "billing_owner"))
            or (int(execution["user_id"]), int(execution["bot_id"]), int(execution["run_id"])) != (
                controller.user_id, controller.bot_id, controller.run_id)
            or int(execution["fencing_token"]) != controller.fencing_token
            or execution["execution_owner"] != controller.owner
            or execution["status"] not in {"accepted", "running"} or not lease or lease <= utc_now()):
        raise LedgerConflict("model admission is not bound to this active execution")
    # A shared current read blocks disabling/deleting the user during send
    # admission, while remaining compatible with ledger INSERT's parent FK S
    # lock. User X -> account X would deadlock old account-X -> FK-user-S code.
    suffix = " LOCK IN SHARE MODE" if _is_mysql_conn(conn) else ""
    user = conn.execute("SELECT enabled FROM user WHERE id=?" + suffix, (controller.user_id,)).fetchone()
    if user is None or user["enabled"] != 1:
        raise LedgerConflict("model owner is disabled or deleted")
    return execution


def _child_allowance(conn, child, requested_input, requested_output, model_step_id):
    """Stricter child envelopes; counters remain in the one locked root ledger."""
    from invstbot_api.harness.children import _snapshot
    local=_snapshot(conn,child["limits_ref"],child["user_id"],child["bot_id"],child["run_id"],"limits")
    suffix=" FOR UPDATE" if _is_mysql_conn(conn) else ""
    rows=conn.execute("SELECT * FROM invstbot_model_attempt WHERE run_id=? AND execution_id=?"+suffix,(child["run_id"],child["execution_id"])).fetchall()
    used_input=used_output=0
    for row in rows:
        if row["status"]=="settled":
            used_input+=int(row["actual_input"] or 0);used_output+=int(row["actual_output"] or 0)
        elif row["status"] not in {"released"}:
            used_input+=row["reserved_input"];used_output+=row["reserved_output"]
    if len(rows)>=local["api_attempts"] or len({r["model_step_id"] for r in rows}|{model_step_id})>local["model_steps"]:
        raise TurnBudgetExceeded("child model allowance exhausted")
    if used_input+requested_input>local["input_tokens"] or used_output>=local["output_tokens"]:
        raise TurnBudgetExceeded("child token allowance exhausted")
    return min(requested_output,local["output_tokens"]-used_output)


def _root_hold(conn, run_id):
    suffix = " FOR UPDATE" if _is_mysql_conn(conn) else ""
    row = conn.execute("SELECT * FROM invstbot_model_root_hold WHERE run_id=?" + suffix, (run_id,)).fetchone()
    return dict(row) if row else None


def _save_hold(conn, hold):
    keys = list(hold)
    values = tuple(hold[k] for k in keys)
    if _root_hold(conn, hold["run_id"]) is None:
        conn.execute("INSERT INTO invstbot_model_root_hold(" + ",".join(keys) + ") VALUES(" + ",".join("?" for _ in keys) + ")", values)
    else:
        keys.remove("run_id")
        conn.execute("UPDATE invstbot_model_root_hold SET " + ",".join(k + "=?" for k in keys) + " WHERE run_id=?",
                     tuple(hold[k] for k in keys) + (hold["run_id"],))


def _final_points(hold, state):
    pricing = json.loads(hold["prices_json"])[hold["final_model_key"]]
    limits = state["limits"]
    return _reserve_priced(pricing, max(limits["final_input_tokens"], int(state.get("final_input_reservation", 0))), limits["final_output_tokens"])


def _priced(snapshot, inp, out, cached=0):
    if snapshot["tokens_per_unit"] != points.TOKENS_PER_PRICE_UNIT:
        raise LedgerConflict("unsupported frozen points unit")
    charged = billable_input_tokens(inp, cached, snapshot["cache_discount_percent"])
    return max(0, points._points_from_prices(charged, out, snapshot["input_price"], snapshot["output_price"]))


def _reserve_priced(snapshot, inp, out):
    """Bound a marginal rounded charge; this is never an actual invoice.

    Half-even rounding can jump by two at .5 ties for a one-point increment
    (round(1.5)-round(.5)). Protect that boundary as well as ordinary ceil.
    """
    def component(value):
        upper = math.ceil(value)
        return upper + (1 if value == upper and upper % 2 else 0)
    unit = snapshot["tokens_per_unit"]
    return component(inp * snapshot["input_price"] / unit) + component(out * snapshot["output_price"] / unit)


def _account_lock(conn, uid, *, allow_missing=False):
    # Never INSERT IGNORE an already-existing account before taking its X lock.
    suffix = " FOR UPDATE" if _is_mysql_conn(conn) else ""
    row = conn.execute("SELECT balance,reserved FROM user_point_account WHERE user_id=?" + suffix, (uid,)).fetchone()
    if row is None:
        if allow_missing:return None
        raise LedgerConflict("points account must exist before admission")
    return dict(row)


def _row(conn, attempt_id, *, lock=False):
    suffix = " FOR UPDATE" if lock and _is_mysql_conn(conn) else ""
    row = conn.execute("SELECT * FROM invstbot_model_attempt WHERE http_attempt_id=?" + suffix, (attempt_id,)).fetchone()
    return dict(row) if row is not None else None


def _receipt(row):
    return {key: row[key] for key in ("http_attempt_id", "model_step_id", "model_call_id", "run_id", "execution_id",
        "status", "reserved_input", "reserved_output", "held_points", "actual_input", "actual_output", "cached_input",
        "total_points", "settlement_revision", "provider_request_id", "provider_outcome", "price_version")}


class ModelAttemptLedger:
    def __init__(self, *, clock=time.time):
        self.clock = clock

    @_transaction_retry
    def observe_final_projection(self, controller, *, execution_id, model_key, final_input_tokens, limits=None, frozen_pricing=None):
        """Persist a trusted research projection before admission/window refusal.

        No HTTP attempt or model step is created here. The raised token and
        account final reserves commit even when the next research call cannot
        fit. SQL root/account locks also protect concurrent permit requests.
        """
        if getattr(controller,"_harness_child_execution_id",None):raise LedgerConflict("child cannot change final hold")
        _identifier(execution_id);model_key=_model_key(model_key);_count(final_input_tokens)
        if final_input_tokens < 1: raise ValueError("final projection must contain input")
        with transaction_scope() as conn:
            root=controller._guard(conn)
            from .microapp_tools import guard_micro_model
            micro_domain=guard_micro_model(conn,controller,root)
            _active_execution(conn,controller,execution_id)
            if micro_domain:return
            if root["phase"] == "finalizing":
                raise LedgerConflict("research projection cannot reopen finalization")
            account=_account_lock(conn,controller.user_id)
            hold=_root_hold(conn,controller.run_id)
            if hold is None:
                hold={"run_id":controller.run_id,"user_id":controller.user_id,"bot_id":controller.bot_id,
                      "final_model_key":model_key,"prices_json":"{}","held_points":0,"required_points":0,
                      "status":"held","updated_at":format_utc_storage()}
            elif hold["final_model_key"]!=model_key or hold["status"] in {"released","consumed"}:
                raise LedgerConflict("root final model/hold policy changed")
            _assert_byok(conn,model_key,controller.user_id)
            prices=json.loads(hold["prices_json"])
            frozen=validate_frozen_pricing(frozen_pricing,model_key) if frozen_pricing is not None else None
            if frozen and model_key in prices and prices[model_key]!=frozen:raise LedgerConflict("model binding price changed")
            if model_key not in prices:prices[model_key]=frozen or _pricing(conn,model_key,controller.user_id)
            hold["prices_json"]=_json(prices)
            view=_BudgetView(json.loads(root["budget_json"] or "{}"),controller.fencing_token)
            TurnBudget(view,limits=limits or configured_limits(),clock=self.clock)
            view.state["final_input_reservation"]=max(int(view.state.get("final_input_reservation",0)),final_input_tokens)
            required=_final_points(hold,view.state)
            increase=min(max(0,required-hold["held_points"]),max(0,account["balance"]-account["reserved"]))
            hold.update(held_points=hold["held_points"]+increase,required_points=required,updated_at=format_utc_storage())
            hold["status"]="held" if hold["held_points"]>=required else "deficit"
            _save_hold(conn,hold);_save_budget(conn,controller.run_id,view.state)
            conn.execute("UPDATE user_point_account SET reserved=reserved+?,updated_at=? WHERE user_id=?",
                         (increase,format_utc_storage(),controller.user_id))
            return {"final_input_reservation":view.state["final_input_reservation"],"held_points":hold["held_points"]}

    @_transaction_retry
    def reserve(self, controller, *, http_attempt_id, model_step_id, model_call_id, execution_id,
                request_sha256, model_key, input_tokens, max_output_tokens, final_input_tokens,
                budget_phase="research", stage="main", limits=None, final_model_key=None, frozen_pricing=None):
        """Reserve once before provider I/O; same identity/hash returns receipt.

        ``limits`` is a server-only test/policy injection. Persisted root limits
        always win. A denied request still commits a larger final high-water.
        The returned request must pass ``begin_send`` before any provider I/O.
        """
        for value in (http_attempt_id, model_step_id, model_call_id, execution_id):
            _identifier(value)
        model_key = _model_key(model_key)
        final_model_key = _model_key(final_model_key or model_key)
        _hash(request_sha256)
        for value in (input_tokens, max_output_tokens, final_input_tokens):
            _count(value)
        if input_tokens < 1 or max_output_tokens < 1 or final_input_tokens < 1 or stage not in STAGES or budget_phase not in {"research", "final"}:
            raise ValueError("invalid model admission")
        if budget_phase == "final" and stage not in {"final", "context_compaction"}:
            raise LedgerConflict("final phase only permits the answer or protected context compaction")
        rejection = None
        result = None
        with transaction_scope() as conn:
            root = controller._guard(conn)  # Bot -> Run -> WorkTurn locks.
            from .microapp_tools import guard_micro_model
            guard_micro_model(conn,controller,root)
            execution=_active_execution(conn, controller, execution_id)
            child=bool(getattr(controller,"_harness_child_execution_id",None))
            if child and (stage!="child" or budget_phase!="research"):raise LedgerConflict("child only permits research child stage")
            if (root["phase"] == "finalizing") != (budget_phase == "final"):
                raise LedgerConflict("budget phase must be granted by the platform")
            account = _account_lock(conn, controller.user_id)
            hold = _root_hold(conn, controller.run_id)
            if hold is not None and hold["final_model_key"] != final_model_key:
                raise LedgerConflict("root final model/hold policy changed")
            existing = _row(conn, http_attempt_id, lock=True)
            identity = {"user_id": controller.user_id, "bot_id": controller.bot_id, "run_id": controller.run_id,
                        "execution_id": execution_id, "fencing_token": controller.fencing_token,
                        "model_step_id": model_step_id, "model_call_id": model_call_id,
                        "request_sha256": request_sha256, "model_key": model_key, "budget_phase": budget_phase, "stage": stage,
                        "requested_input": input_tokens, "requested_output": max_output_tokens,
                        "final_projection_input": final_input_tokens}
            if existing:
                if any(existing[key] != value for key, value in identity.items()):
                    raise LedgerConflict("attempt identity/request changed")
                return _receipt(existing)
            _assert_byok(conn, model_key, controller.user_id)
            _assert_byok(conn, final_model_key, controller.user_id)
            micro_domain=guard_micro_model(conn,controller,root,model_call_id=model_call_id,execution_id=execution_id,input_tokens=input_tokens,output_tokens=max_output_tokens,stage=stage)
            if child and (hold is None or hold["status"]!="held"):
                raise LedgerConflict("child requires an already funded root final hold")
            if hold is None:
                hold = {"run_id": controller.run_id, "user_id": controller.user_id, "bot_id": controller.bot_id,
                        "final_model_key": final_model_key, "prices_json": "{}", "held_points": 0,
                        "required_points": 0, "status": "held", "updated_at": format_utc_storage()}
            elif hold["final_model_key"] != final_model_key or hold["status"] == "released":
                raise LedgerConflict("root final model/hold policy changed")
            prices = json.loads(hold["prices_json"])
            frozen=validate_frozen_pricing(frozen_pricing,model_key) if frozen_pricing is not None else None
            if frozen and model_key in prices and prices[model_key]!=frozen:raise LedgerConflict("model binding price changed")
            if child and model_key not in prices:raise LedgerConflict("child cannot select another price book")
            for key in (model_key, final_model_key):
                if key not in prices:
                    prices[key] = frozen if frozen and key==model_key else _pricing(conn, key, controller.user_id)
            hold["prices_json"] = _json(prices)
            old_final_hold = hold["held_points"]
            budget_state = json.loads(root["budget_json"] or "{}")
            view = _BudgetView(copy.deepcopy(budget_state), controller.fencing_token)
            budget = TurnBudget(view, limits=limits or configured_limits(), clock=self.clock)
            if budget_phase == "final":
                budget.start_finalizing()
                max_output_tokens=min(max_output_tokens,budget.limits.final_output_tokens)
            baseline = copy.deepcopy(view.state)
            final = budget_phase == "final"
            wire_steps = view.state.setdefault("proxy_model_steps", {})
            step_key="!child_"+hashlib.sha256((execution_id+":"+model_step_id).encode()).hexdigest() if child else model_step_id
            if child:
                max_output_tokens=_child_allowance(conn,execution,input_tokens,max_output_tokens,model_step_id)
            step = wire_steps.get(step_key)
            try:
                if step is None:
                    native_step = budget.begin_step(stage=stage, final=final)
                    wire_steps[step_key] = {"native_step": native_step, "stage": stage, "phase": budget_phase,
                                                "fence": controller.fencing_token}
                else:
                    if (step["stage"], step["phase"], step["fence"]) != (stage, budget_phase, controller.fencing_token):
                        raise LedgerConflict("logical decision identity changed")
                    native_step = step["native_step"]
                ticket = budget.reserve_attempt(step_id=native_step, input_tokens=input_tokens,
                    max_output_tokens=max_output_tokens, model=model_key, final=final,
                    final_input_tokens=None if child or micro_domain else final_input_tokens)
                native = view.state["attempts"][ticket["attempt_id"]]
                pricing = prices[model_key]
                held = _reserve_priced(pricing, native["reserved_input"], native["reserved_output"])
            except (TurnBudgetExceeded, points.InsufficientPointsError) as exc:
                # Restore rejected admission's counters while retaining the
                # discovered reserve; raising inside this SQL scope loses it.
                baseline["final_input_reservation"] = max(int(baseline.get("final_input_reservation", 0)),
                    int(view.state.get("final_input_reservation", 0)))
                _save_budget(conn, controller.run_id, baseline)
                rejection = exc
            protected = not final or stage == "context_compaction"
            if protected and child:
                # A child spends only the root's unprotected balance. It may
                # neither initialize nor raise/release the final answer hold.
                spendable=max(0,account["balance"]-account["reserved"])
                if rejection is None and held>spendable:rejection=points.InsufficientPointsError("child must preserve root final hold")
            elif protected:
                # Native micro-app delivery is a trusted sealed workspace,
                # without a separate final-model call. Charge every real coding
                # or vision attempt, but reserve no hypothetical chat answer.
                hold["required_points"] = 0 if micro_domain else _final_points(hold, view.state)
                available = max(0, account["balance"] - account["reserved"])
                increase = min(max(0, hold["required_points"] - old_final_hold), available)
                hold["held_points"] += increase
                hold["status"] = "held" if hold["held_points"] >= hold["required_points"] else "deficit"
                spendable = available - increase
                if rejection is None and (hold["status"] == "deficit" or held > spendable):
                    rejection = points.InsufficientPointsError("provider attempt must leave durable final points reserved")
            else:
                spendable = account["balance"] - account["reserved"] + old_final_hold
                if rejection is None and held > max(0, spendable):
                    rejection = points.InsufficientPointsError("insufficient balance for final provider attempt")
                if rejection is None:
                    hold.update(held_points=0, status="consumed")
            if not child:
                hold["updated_at"] = format_utc_storage()
                _save_hold(conn, hold)
            if rejection is not None:
                baseline["final_input_reservation"] = max(int(baseline.get("final_input_reservation", 0)),
                    int(view.state.get("final_input_reservation", 0)))
                _save_budget(conn, controller.run_id, baseline)
                conn.execute("UPDATE user_point_account SET reserved=reserved+?,updated_at=? WHERE user_id=?",
                    (hold["held_points"] - old_final_hold, format_utc_storage(), controller.user_id))
            else:
                native["http_attempt_id"] = http_attempt_id
                _save_budget(conn, controller.run_id, view.state)
                conn.execute("UPDATE user_point_account SET reserved=reserved+?,updated_at=? WHERE user_id=?",
                             (held + hold["held_points"] - old_final_hold, format_utc_storage(), controller.user_id))
                now = format_utc_storage()
                row = {**identity, "http_attempt_id": http_attempt_id, "budget_attempt_id": ticket["attempt_id"],
                       "reserved_input": native["reserved_input"], "reserved_output": native["reserved_output"],
                       "held_points": held, "pricing_json": _json(pricing), "price_version": pricing["version"],
                       "status": "reserved", "created_at": now, "updated_at": now}
                keys = list(row)
                conn.execute("INSERT INTO invstbot_model_attempt(" + ",".join(keys) + ") VALUES(" + ",".join("?" for _ in keys) + ")",
                             tuple(row[k] for k in keys))
                result = _receipt(_row(conn, http_attempt_id))
        if rejection is not None:
            raise rejection
        return result

    @_transaction_retry
    def begin_send(self, controller, http_attempt_id):
        """CAS once immediately before I/O. False means never send again."""
        identity = self._accounting_identity(http_attempt_id)
        with transaction_scope() as conn:
            root = controller._guard(conn)
            from .microapp_tools import guard_micro_model
            guard_micro_model(conn,controller,root)
            execution=_active_execution(conn, controller, identity["execution_id"])
            if getattr(controller,"_harness_child_execution_id",None) and (identity["stage"]!="child" or identity["budget_phase"]!="research"):
                raise LedgerConflict("child attempt phase invalid")
            _account_lock(conn, controller.user_id)
            _root_hold(conn, controller.run_id)
            row = _row(conn, _identifier(http_attempt_id), lock=True)
            if not row or (row["run_id"], row["user_id"], row["bot_id"], row["fencing_token"]) != (
                    controller.run_id, controller.user_id, controller.bot_id, controller.fencing_token):
                raise LedgerConflict("attempt does not belong to this execution")
            _assert_byok(conn, row["model_key"], controller.user_id)
            if (root["phase"] == "finalizing") != (row["budget_phase"] == "final"):
                raise LedgerConflict("reserved attempt belongs to a closed budget phase")
            if row["status"] != "reserved":
                return False
            guard_micro_model(conn,controller,root,model_call_id=row["model_call_id"],execution_id=row["execution_id"],input_tokens=0,output_tokens=0,stage=row["stage"],check_counts=False)
            view=_BudgetView(json.loads(root["budget_json"] or "{}"),controller.fencing_token)
            budget=TurnBudget(view,limits=configured_limits(),clock=self.clock)
            if budget.remaining_seconds(final=row["budget_phase"]=="final")<=0:
                raise TurnBudgetExceeded("turn allowance expired before provider send")
            conn.execute("UPDATE invstbot_model_attempt SET status='sending',updated_at=? WHERE http_attempt_id=? AND status='reserved'",
                         (format_utc_storage(), http_attempt_id))
            return True

    def _accounting_identity(self, attempt_id):
        with get_conn() as conn:
            row = _row(conn, _identifier(attempt_id))
        if row is None:
            raise LedgerConflict("unknown model attempt")
        return row

    @staticmethod
    def _lock_accounting(conn, identity):
        # Accounting deliberately checks owner but not live business fence:
        # cancelled/expired work may still owe an already incurred bill.
        _owned(conn, identity["user_id"], identity["bot_id"], identity["run_id"], locking=True)
        root = _state(conn, identity["user_id"], identity["bot_id"], identity["run_id"], locking=True)
        account = _account_lock(conn, identity["user_id"])
        hold = _root_hold(conn, identity["run_id"])
        return root, account, hold, _row(conn, identity["http_attempt_id"], lock=True)

    @_transaction_retry
    def mark_unknown(self, http_attempt_id):
        identity = self._accounting_identity(http_attempt_id)
        with transaction_scope() as conn:
            root, _, _, row = self._lock_accounting(conn, identity)
            if row["status"] not in {"sending", "unknown"}:
                raise LedgerConflict("only a possibly sent attempt can become unknown")
            state = json.loads(root["budget_json"])
            state["attempts"][row["budget_attempt_id"]]["status"] = "unknown"
            _save_budget(conn, row["run_id"], state)
            conn.execute("UPDATE invstbot_model_attempt SET status='unknown',updated_at=? WHERE http_attempt_id=?",
                         (format_utc_storage(), http_attempt_id))
            return _receipt(_row(conn, http_attempt_id))

    @_transaction_retry
    def release_unsent(self, http_attempt_id):
        """Only CAS-proven never-sent attempts can release without usage."""
        identity = self._accounting_identity(http_attempt_id)
        with transaction_scope() as conn:
            root, account, _, row = self._lock_accounting(conn, identity)
            if row["status"] == "released":
                return _receipt(row)
            if row["status"] != "reserved":
                raise LedgerConflict("sending/unknown is not proof of a free attempt")
            if account["reserved"] < row["held_points"]:
                raise LedgerConflict("durable reservation/account mismatch")
            state = json.loads(root["budget_json"])
            state["attempts"][row["budget_attempt_id"]].update(status="cancelled", charged_input=0, charged_output=0, usage_known=True)
            _save_budget(conn, row["run_id"], state)
            conn.execute("UPDATE user_point_account SET reserved=reserved-?,updated_at=? WHERE user_id=?",
                         (row["held_points"], format_utc_storage(), row["user_id"]))
            conn.execute("UPDATE invstbot_model_attempt SET status='released',held_points=0,actual_input=0,actual_output=0,cached_input=0,updated_at=? WHERE http_attempt_id=?",
                         (format_utc_storage(), http_attempt_id))
            return _receipt(_row(conn, http_attempt_id))

    @_transaction_retry
    def settle(self, http_attempt_id, *, input_tokens, output_tokens, cached_input_tokens,
               receipt_sha256, receipt_revision=1, provider_request_id="", provider_outcome="succeeded"):
        """Trusted provider receipt only; duplicate revisions are no-ops.

        Usage exceeding a reservation remains factual. Existing overdraft/floor
        policy applies; any unpaid remainder is durably queued in the existing
        pending-charge table in this same transaction. Corrections with an open
        remainder require finance review rather than an unsafe automatic refund.
        """
        for value in (input_tokens, output_tokens, cached_input_tokens, receipt_revision):
            _count(value)
        _hash(receipt_sha256)
        if (cached_input_tokens > input_tokens or receipt_revision < 1 or not isinstance(provider_request_id, str)
                or len(provider_request_id) > 128 or provider_outcome not in {"succeeded", "failed"}):
            raise ValueError("invalid provider receipt")
        identity = self._accounting_identity(http_attempt_id)
        usage = {"input_tokens": input_tokens, "output_tokens": output_tokens, "cached_input_tokens": cached_input_tokens}
        with transaction_scope() as conn:
            root, account, hold, row = self._lock_accounting(conn, identity)
            previous = conn.execute("SELECT * FROM invstbot_model_settlement WHERE http_attempt_id=? AND revision=?",
                                    (http_attempt_id, receipt_revision)).fetchone()
            if previous:
                if (previous["receipt_sha256"] != receipt_sha256 or previous["usage_json"] != _json(usage)
                        or previous["provider_request_id"] != provider_request_id or previous["provider_outcome"] != provider_outcome):
                    raise LedgerConflict("same receipt revision has different facts")
                return _receipt(row)
            if row["status"] not in {"sending", "unknown", "settled"} or receipt_revision != row["settlement_revision"] + 1:
                raise LedgerConflict("receipt is not the next revision of a sent attempt")
            if row["provider_request_id"] and provider_request_id != row["provider_request_id"]:
                raise LedgerConflict("provider request identity changed")
            base_ref = "model-attempt:" + http_attempt_id
            pricing = json.loads(row["pricing_json"])
            suffix = " FOR UPDATE" if _is_mysql_conn(conn) else ""
            group = conn.execute("SELECT http_attempt_id,actual_input,actual_output,cached_input,total_points "
                "FROM invstbot_model_attempt WHERE run_id=? AND model_key=? AND price_version=?" + suffix,
                (row["run_id"], row["model_key"], row["price_version"])).fetchall()
            if receipt_revision > 1:
                prefixes = tuple("model-attempt:" + item["http_attempt_id"] + ":" for item in group)
                pending = conn.execute("SELECT ref_id FROM pending_point_charge WHERE user_id=? AND run_id=?", (row["user_id"], row["run_id"])).fetchall()
                if any(item["ref_id"].startswith(prefixes) for item in pending):
                    raise LedgerConflict("receipt correction with unpaid remainder requires finance review")
            before_in = sum(item["actual_input"] or 0 for item in group)
            before_out = sum(item["actual_output"] or 0 for item in group)
            before_cached = sum(item["cached_input"] or 0 for item in group)
            before_points = _priced(pricing, before_in, before_out, before_cached)
            if sum(item["total_points"] for item in group) != before_points:
                raise LedgerConflict("cumulative points allocation invariant failed")
            after_points = _priced(pricing, before_in - (row["actual_input"] or 0) + input_tokens,
                before_out - (row["actual_output"] or 0) + output_tokens,
                before_cached - (row["cached_input"] or 0) + cached_input_tokens)
            difference = after_points - before_points
            # This attempt owns a unique marginal posting. A correction may
            # produce a negative net allocation; the group total still equals
            # the unchanged cumulative legacy token-pricing formula.
            total = row["total_points"] + difference
            if account["reserved"] < row["held_points"]:
                raise LedgerConflict("durable reservation/account mismatch")
            available = account["balance"] - account["reserved"] + row["held_points"]
            deduct, remainder = difference, 0
            if difference > available:
                slack = points._overdraft_slack(row["held_points"])
                floor = points.balance_floor()
                if difference - available > slack or account["balance"] - difference < floor:
                    deduct = min(difference, max(0, account["balance"] - floor))
                    remainder = difference - deduct
            ref = base_ref if receipt_revision == 1 else base_ref + ":adjustment:" + str(receipt_revision)
            if conn.execute("SELECT id FROM user_point_transaction WHERE user_id=? AND type='consume' AND ref_id=?", (row["user_id"], ref)).fetchone():
                raise LedgerConflict("points posting exists without settlement receipt")
            conn.execute("INSERT INTO user_point_transaction(user_id,delta,type,model_key,tokens_input,tokens_output,points,ref_id,note) VALUES(?,?,'consume',?,?,?,?,?,?)",
                         (row["user_id"], -deduct, row["model_key"], input_tokens, output_tokens, deduct, ref, "model-proxy" if receipt_revision == 1 else "model-proxy-receipt-correction"))
            if remainder:
                pending_ref = ref + ":remainder"
                payload = _json({"user_id": row["user_id"], "remaining_points": remainder, "ref_id": pending_ref, "original_ref_id": ref})
                conn.execute("INSERT INTO pending_point_charge(ref_id,user_id,kind,run_id,payload) VALUES(?,?,'remainder',?,?)",
                             (pending_ref, row["user_id"], row["run_id"], payload))
            state = json.loads(root["budget_json"])
            native = state["attempts"][row["budget_attempt_id"]]
            native.update(status=provider_outcome, charged_input=input_tokens, charged_output=output_tokens,
                          usage_known=True, usage=usage, finished_at=self.clock())
            if native.get("adaptive_final_reserve"):
                state["final_input_reservation"] = max(int(state.get("final_input_reservation", 0)), input_tokens)
            final_delta = 0
            if hold is not None:
                old_final = hold["held_points"]
                if root["phase"] in {"completed", "partial", "failed", "cancelled"}:
                    hold.update(held_points=0, status="released")
                elif hold["status"] not in {"consumed", "released"}:
                    desired = _final_points(hold, state)
                    capacity = max(0, account["balance"] - deduct - account["reserved"] + row["held_points"] + old_final)
                    hold.update(held_points=min(desired, capacity), required_points=desired,
                                status="held" if capacity >= desired else "deficit")
                final_delta = hold["held_points"] - old_final
                hold["updated_at"] = format_utc_storage()
                _save_hold(conn, hold)
            conn.execute("UPDATE user_point_account SET balance=balance-?,reserved=reserved-?+?,updated_at=? WHERE user_id=?",
                         (deduct, row["held_points"], final_delta, format_utc_storage(), row["user_id"]))
            _save_budget(conn, row["run_id"], state)
            conn.execute("INSERT INTO invstbot_model_settlement(http_attempt_id,revision,receipt_sha256,usage_json,total_points,posted_delta,provider_request_id,provider_outcome,created_at) VALUES(?,?,?,?,?,?,?,?,?)",
                         (http_attempt_id, receipt_revision, receipt_sha256, _json(usage), total, -deduct, provider_request_id, provider_outcome, format_utc_storage()))
            conn.execute("UPDATE invstbot_model_attempt SET status='settled',held_points=0,actual_input=?,actual_output=?,cached_input=?,total_points=?,settlement_revision=?,provider_request_id=?,provider_outcome=?,updated_at=? WHERE http_attempt_id=?",
                         (input_tokens, output_tokens, cached_input_tokens, total, receipt_revision, provider_request_id, provider_outcome, format_utc_storage(), http_attempt_id))
            return _receipt(_row(conn, http_attempt_id))

    @_transaction_retry
    def release_final_hold(self, user_id, bot_id, run_id):
        """Terminal reconciliation only; unknown attempt holds are untouched."""
        with transaction_scope() as conn:
            _owned(conn, int(user_id), int(bot_id), int(run_id), locking=True)
            root = _state(conn, int(user_id), int(bot_id), int(run_id), locking=True)
            if root["phase"] not in {"completed", "partial", "failed", "cancelled"}:
                raise LedgerConflict("only terminal roots may release final hold")
            account = _account_lock(conn, int(user_id), allow_missing=True)
            hold = _root_hold(conn, int(run_id))
            if account is None:
                attempt=conn.execute('SELECT http_attempt_id FROM invstbot_model_attempt WHERE run_id=? LIMIT 1'+(' FOR UPDATE' if _is_mysql_conn(conn) else ''),(int(run_id),)).fetchone()
                if hold is None and attempt is None:return 0
                raise LedgerConflict('durable billing state requires a points account')
            if hold is None or hold["held_points"] == 0:
                return 0
            amount = hold["held_points"]
            if account["reserved"] < amount:
                raise LedgerConflict("durable final reservation/account mismatch")
            conn.execute("UPDATE user_point_account SET reserved=reserved-?,updated_at=? WHERE user_id=?", (amount, format_utc_storage(), user_id))
            hold.update(held_points=0, status="released", updated_at=format_utc_storage())
            _save_hold(conn, hold)
            return amount

    def run_summary(self, user_id, bot_id, run_id):
        with get_conn() as conn:
            _owned(conn, int(user_id), int(bot_id), int(run_id))
            rows = conn.execute("SELECT * FROM invstbot_model_attempt WHERE run_id=? AND user_id=? AND bot_id=?", (run_id, user_id, bot_id)).fetchall()
            final = conn.execute("SELECT held_points,status FROM invstbot_model_root_hold WHERE run_id=? AND user_id=? AND bot_id=?", (run_id, user_id, bot_id)).fetchone()
        return {"run_id": int(run_id), "billing_owner": BILLING_OWNER, "attempts": [_receipt(r) for r in rows],
                "settled_points": sum(r["total_points"] for r in rows), "held_points": sum(r["held_points"] for r in rows) + (final["held_points"] if final else 0),
                "final_reserved_points": final["held_points"] if final else 0, "final_reserve_status": final["status"] if final else "absent",
                "unknown_attempts": sum(r["status"] in {"sending", "unknown"} for r in rows),
                "settlement_revision": sum(r["settlement_revision"] for r in rows)}
