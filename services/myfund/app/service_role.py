"""Explicit deployment roles and trusted in-process adapters; never prompt driven."""
from __future__ import annotations

from contextvars import ContextVar
import os

_ADMISSION_HOOK = None
_MICROAPP_ADMISSION_HOOK = None
_CONTROL_COMPONENTS = {}
_ACTOR = ContextVar("invstbot_control_command_actor", default=None)


def current_role():
    from . import config
    role = os.getenv("INVSTBOT_SERVICE_ROLE", getattr(config, "INVSTBOT_SERVICE_ROLE", "combined"))
    if role not in {"combined", "api", "control", "gateway"}:
        raise RuntimeError("INVSTBOT_SERVICE_ROLE must be combined, api, control or gateway")
    return role


def require_execution():
    if current_role() == "api":
        raise RuntimeError("API role cannot execute models or agent tools; submit durable work")
    actor=command_actor()
    if actor is not None and not actor.get("_lease",{}).get("active",True):
        raise RuntimeError("Control command execution authorization was revoked")


def register_admission_hook(hook):
    global _ADMISSION_HOOK
    if not callable(hook): raise TypeError("admission hook must be callable")
    _ADMISSION_HOOK = hook


def register_microapp_admission_hook(hook):
    global _MICROAPP_ADMISSION_HOOK
    if not callable(hook):raise TypeError('micro-app admission hook must be callable')
    _MICROAPP_ADMISSION_HOOK=hook


def admit_microapp(user,app_id,**request):
    if _MICROAPP_ADMISSION_HOOK is None:return None
    return _MICROAPP_ADMISSION_HOOK(user,app_id,**request)


def durable_admission_required():
    return current_role()!="combined" or _ADMISSION_HOOK is not None


def require_product_admission():
    if current_role()=="gateway" and _ADMISSION_HOOK is None:
        raise RuntimeError("Gateway product admission requires an explicit routing policy")


def require_control_consumer():
    if current_role() not in {"combined","control"}:
        raise RuntimeError("Product workers require the combined/control role")


def admit_new_run(conn, *, user_id, bot_id, run_id, text, origin="message"):
    require_product_admission()
    if _ADMISSION_HOOK is not None:
        return _ADMISSION_HOOK(conn, user_id=user_id, bot_id=bot_id, run_id=run_id, text=text, origin=origin)
    from .mybot_turn_store import ensure_turn
    return ensure_turn(user_id, bot_id, run_id, text=text, origin=origin)


def register_control_component(name, factory):
    if not callable(factory) or not name: raise TypeError("invalid control component")
    _CONTROL_COMPONENTS[str(name)] = factory


def control_components():
    return dict(_CONTROL_COMPONENTS)


def command_actor():
    return _ACTOR.get() if current_role() == "control" else None
