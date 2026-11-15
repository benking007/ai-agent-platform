"""Install explicit platform hooks. Default legacy startup does no Agim I/O."""
from __future__ import annotations

import os
import asyncio

from .settings import HarnessSettings


def install_admission(*, settings=None, env=None):
    """Public routing only; Gateway never loads Control keys or consumers."""
    from app.service_role import register_admission_hook
    from app.mybot_turn_store import ensure_turn
    from app.mybot_harness_binding import pin_run

    source=os.environ if env is None else env
    effective = settings if settings is not None else HarnessSettings.from_environment(source)
    from .microapp_store import install_microapp_admission
    install_microapp_admission(effective,source)
    if effective is None:
        # Read/model-only Gateway may omit routing. Deriving product work then
        # fails closed. Explicit legacy is a real, operator-selected policy.
        if source.get("INVSTBOT_HARNESS_BACKEND")=="legacy":
            def admit_legacy(conn,*,user_id,bot_id,run_id,text,origin="message"):
                ensure_turn(user_id,bot_id,run_id,text=text,origin=origin)
            register_admission_hook(admit_legacy)
        return None

    def admit(conn, *, user_id, bot_id, run_id, text, origin="message"):
        ensure_turn(int(user_id), int(bot_id), int(run_id), text=text, origin=origin)
        endpoint = effective.select(bot_id)
        if endpoint is not None:
            pin_run(int(user_id), int(bot_id), int(run_id), runtime_backend="agim",
                    runtime_version=effective.runtime_pin(endpoint), protocol_version=1,
                    billing_owner="model_proxy_attempt_v1")

    register_admission_hook(admit)
    return effective


def install(*, settings=None, env=None):
    from app.service_role import register_control_component
    effective=install_admission(settings=settings,env=env)
    if effective is None:return None
    from app.mybot_stream import register_remote_stream_reader
    from .store import EngineStore
    register_remote_stream_reader(EngineStore().public_stream)

    async def run_forever():
        # API startup registers the callable but never constructs a client,
        # reads signing keys or starts an execution consumer.
        from .worker import HarnessWorker
        worker = await asyncio.to_thread(HarnessWorker.from_environment, effective)
        try:
            await worker.run_forever()
        finally:
            await worker.aclose()

    register_control_component("agim_harness", run_forever)
    return effective
