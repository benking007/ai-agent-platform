"""Micro research owner API and anonymous latest-green share API."""
from __future__ import annotations

import asyncio
import json
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from .auth import get_current_user
from . import micro_research_store as store
from .micro_research_data import _stock_params, permission_for, query_public_data
from .micro_research_observability import emit

router = APIRouter(tags=["micro-research"])
CurrentUser = Annotated[dict, Depends(get_current_user)]
PUBLIC_HEADERS = {"Cache-Control": "no-store", "X-Robots-Tag": "noindex, nofollow, noarchive",
                  "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}


class StrictBody(BaseModel):
    model_config = ConfigDict(extra="forbid")


class CreateAppIn(StrictBody):
    title: str = Field(min_length=1, max_length=160)
    prompt: str = Field(min_length=1, max_length=8000)
    bot_id: int | None = Field(default=None, ge=1)


class GenerateAttachmentIn(BaseModel):
    """Same attachment row the chat message API already accepts. Bytes stay in the upload."""
    id: str = Field(min_length=8, max_length=64, pattern=r"^[0-9a-fA-F-]{8,64}$")
    kind: Literal["image", "file"] = "file"
    name: str | None = Field(default=None, max_length=256)


class GenerateIn(StrictBody):
    prompt: str | None = Field(default=None, min_length=1, max_length=8000)
    instruction: str | None = Field(default=None, min_length=1, max_length=8000)
    base_run_id: str | None = Field(default=None, pattern=r"^[a-f0-9]{32}$")
    base_version: int | None = Field(default=None, ge=1)
    restart: bool = False
    attachments: list[GenerateAttachmentIn] | None = Field(default=None, max_length=6)

    @model_validator(mode="after")
    def one_kind_of_request(self):
        if self.prompt is not None and self.instruction is not None:
            raise ValueError("请只提交生成提示词或修改要求")
        if self.restart and (self.instruction is not None or self.base_run_id is not None or self.base_version is not None):
            raise ValueError("重新生成不能同时继续修改")
        if (self.base_run_id is not None and self.base_version is not None) or ((self.base_run_id is not None or self.base_version is not None) and self.instruction is None):
            raise ValueError("修改来源必须唯一且只能用于继续修改")
        return self


class SaveIn(StrictBody):
    run_id: str = Field(pattern=r"^[a-f0-9]{32}$")


class VersionIn(StrictBody):
    version: int = Field(ge=1)


class DataIn(StrictBody):
    method: str = Field(min_length=1, max_length=32)
    params: dict[str, Any] = Field(default_factory=dict)

    @field_validator("params")
    @classmethod
    def bounded_params(cls, value):
        if len(json.dumps(value, ensure_ascii=False).encode("utf-8")) > 16_000:
            raise ValueError("数据请求参数过长")
        return value


def _private(response: Response) -> None:
    response.headers["Cache-Control"] = "no-store"


@router.get("/api/mybot/micro-apps")
def list_apps(user: CurrentUser, response: Response):
    _private(response)
    return {"items": store.list_apps(int(user["id"]))}


@router.post("/api/mybot/micro-apps", status_code=201)
def create_app(body: CreateAppIn, user: CurrentUser, response: Response):
    _private(response)
    return store.create_app(int(user["id"]), body.title, body.prompt, body.bot_id)


def generation_model(uid: int, bot_id: int | None = None) -> dict:
    from .mybot_models import resolve_mybot_model
    from .user_llm_keys import is_byok_model_key
    route = resolve_mybot_model(None, user_id=uid, bot_id=bot_id)
    byok = is_byok_model_key(route.key)
    return {"byok": byok, "model": route.backend if byok else ""}


@router.get("/api/mybot/micro-apps/generation-model")
def get_generation_model(user: CurrentUser, response: Response,
                         bot_id: Annotated[int | None, Query(ge=1)] = None):
    _private(response)
    return generation_model(int(user["id"]), bot_id)


@router.get("/api/mybot/micro-apps/{app_id}")
def get_app(app_id: str, user: CurrentUser, response: Response):
    _private(response)
    return store.get_app(int(user["id"]), app_id)


def _image_attachments(items: list[dict], user_id: int) -> list[dict]:
    """Resolve chat upload ids. Kind follows the file, and only images are kept."""
    from .uploads import IMAGE_EXTS, resolve_upload_path, sanitize_filename
    out = []
    for item in items:
        file_id = str(item.get("id") or "").strip().lower()
        path = resolve_upload_path(file_id, user_id)
        if path is None:
            raise HTTPException(400, "附件不存在或非法")
        if path.suffix.lower().lstrip(".") not in IMAGE_EXTS:
            raise HTTPException(400, "只能附上图片")
        out.append({"id": file_id, "kind": "image", "name": sanitize_filename(item.get("name") or path.name)})
    return out


async def start_generation(uid: int, app_id: str, *, prompt: str | None = None, instruction: str | None = None,
                           base_run_id: str | None = None, base_version: int | None = None, actor=None,
                           source_hints: list | None = None, restart: bool = False,
                           attachments: list | None = None) -> dict:
    from .service_role import current_role,admit_microapp
    # Hints stay on the native transport. Both transports share the harness core,
    # and restart means the next run must not load a failure draft.
    native=await asyncio.to_thread(admit_microapp,actor or {'id':uid},app_id,prompt=prompt,instruction=instruction,base_run_id=base_run_id,base_version=base_version,
                                   restart=restart, attachments=attachments or None, **({'source_hints':source_hints} if source_hints else {}))
    if native is not None:return native
    if current_role()=='gateway':raise HTTPException(403,'该操作暂未开放')
    if current_role()=="api":
        from .db import transaction_scope
        from .service_commands import enqueue_micro
        def admit():
            run = None
            try:
                with transaction_scope():
                    run=store.create_run(uid,app_id,prompt,instruction=instruction,base_run_id=base_run_id,base_version=base_version,queued_for_control=True,restart=restart,attachments=attachments or None)
                    enqueue_micro(actor or {"id":uid},app_id,run["id"])
                    return store.get_run(uid,app_id,run["id"])
            except BaseException:
                if run is not None:
                    store._remove_workspace(uid, app_id, run["id"])
                raise
        return await asyncio.to_thread(admit)
    from .micro_research_generation import generate_app
    from .background_tasks import BackgroundTaskRejected, spawn_background_task
    run = await asyncio.to_thread(store.create_run, uid, app_id, prompt, instruction=instruction,
                                  base_run_id=base_run_id, base_version=base_version, restart=restart,
                                  attachments=attachments or None)
    try:
        spawn_background_task(generate_app(uid, app_id, run["id"]), name=f"micro-research:{run['id']}")
    except BackgroundTaskRejected:
        await asyncio.to_thread(store.finish_run, uid, app_id, run["id"], "failed",
                                error="service_restarting", billing={"status": "not_charged", "points": 0, "refunded_points": 0})
        raise HTTPException(503, "服务正在重启，请稍后重试") from None
    return await asyncio.to_thread(store.get_run, uid, app_id, run["id"])


@router.post("/api/mybot/micro-apps/{app_id}/generate", status_code=202)
async def generate(app_id: str, body: GenerateIn, user: CurrentUser, response: Response):
    uid = int(user["id"])
    raw = [item.model_dump() for item in (body.attachments or [])]
    images = await asyncio.to_thread(_image_attachments, raw, uid) if raw else None
    run = await start_generation(uid, app_id, prompt=body.prompt, instruction=body.instruction,
                                 base_run_id=body.base_run_id, base_version=body.base_version, actor=user,
                                 restart=body.restart, attachments=images)
    _private(response)
    return {"run": run}


@router.get("/api/mybot/micro-apps/{app_id}/runs/{run_id}")
def get_run(app_id: str, run_id: str, user: CurrentUser, response: Response):
    _private(response)
    return {"run": store.get_run(int(user["id"]), app_id, run_id)}


@router.post("/api/mybot/micro-apps/{app_id}/runs/{run_id}/resume", status_code=202)
async def resume(app_id: str, run_id: str, user: CurrentUser, response: Response):
    from .micro_research_generation import generate_app
    from .background_tasks import BackgroundTaskRejected, spawn_background_task
    uid = int(user["id"])
    if not await asyncio.to_thread(store.coding_session_resumable, uid, app_id, run_id):
        raise HTTPException(409, "当前任务不可恢复，可能仍在运行或已经完成")
    from .service_role import current_role,admit_microapp
    native=await asyncio.to_thread(admit_microapp,user,app_id,run_id=run_id)
    if native is not None:
        _private(response)
        return {'run':native}
    def pinned_native():
        from .mybot_internal import native_micro_bound
        with store.get_conn() as conn:return native_micro_bound(conn,run_id)
    if await asyncio.to_thread(pinned_native):raise HTTPException(503,'应用服务暂时不可用，请稍后恢复')
    if current_role()=='gateway':raise HTTPException(403,'该操作暂未开放')
    if current_role()=="api":
        from .service_commands import enqueue_micro
        await asyncio.to_thread(enqueue_micro,user,app_id,run_id)
        _private(response)
        return {"run":await asyncio.to_thread(store.get_run,uid,app_id,run_id)}
    try:
        spawn_background_task(generate_app(uid, app_id, run_id), name=f"micro-research-resume:{run_id}")
    except BackgroundTaskRejected:
        raise HTTPException(503, "服务正在重启，请稍后恢复") from None
    _private(response)
    return {"run": await asyncio.to_thread(store.get_run, uid, app_id, run_id)}


@router.post("/api/mybot/micro-apps/{app_id}/save")
def save(app_id: str, body: SaveIn, user: CurrentUser, response: Response):
    _private(response)
    app = store.save_run(int(user["id"]), app_id, body.run_id)
    emit("transition", app_id=app_id, run_id=body.run_id, stage="draft_saved", version=app["latest_version"])
    return app


@router.post("/api/mybot/micro-apps/{app_id}/publish")
@router.post("/api/mybot/micro-apps/{app_id}/rollback")
def publish(app_id: str, body: VersionIn, user: CurrentUser, response: Response):
    _private(response)
    app = store.publish_version(int(user["id"]), app_id, body.version)
    emit("transition", app_id=app_id, stage="published", version=body.version)
    return app


@router.post("/api/mybot/micro-apps/{app_id}/runs/{run_id}/discard")
def discard(app_id: str, run_id: str, user: CurrentUser, response: Response):
    _private(response)
    return {"run": store.discard_run(int(user["id"]), app_id, run_id)}


@router.post("/api/mybot/micro-apps/{app_id}/runs/{run_id}/stop")
def stop(app_id: str, run_id: str, user: CurrentUser, response: Response):
    from .micro_research_billing import refund_generation
    from .points import _user_account_lock
    _private(response)
    uid = int(user["id"])
    from .mybot_internal import native_micro_bound,native_micro_accounting
    with store.get_conn() as conn:
        store._own(conn,uid,app_id)
        store._run(conn,uid,app_id,run_id)
        native=native_micro_bound(conn,run_id)
    def settle():
        if not native:return refund_generation(uid,run_id)
        with store.get_conn() as conn:return native_micro_accounting(conn,run_id)['billing']
    with _user_account_lock(uid):
        try:
            run = store.stop_run(uid, app_id, run_id, settle)
        except HTTPException:
            raise
        except Exception:
            # Persist the stop fence even if the ledger is temporarily down.
            run = store.stop_run(uid, app_id, run_id, lambda: {"status": "usage_pending","billing_owner":"model_proxy_attempt_v1"} if native else {"status":"refund_pending"})
    return {"run": run}


@router.get("/api/mybot/micro-apps/{app_id}/runs/{run_id}/runtime")
def candidate_runtime(app_id: str, run_id: str, user: CurrentUser, response: Response):
    _private(response)
    return store.get_candidate_runtime(int(user["id"]), app_id, run_id)


@router.get("/api/mybot/micro-apps/{app_id}/versions/{version}/runtime")
def version_runtime(app_id: str, version: int, user: CurrentUser, response: Response):
    _private(response)
    return store.get_runtime(int(user["id"]), app_id, version)


@router.get("/api/mybot/micro-apps/{app_id}/runtime")
def runtime(app_id: str, user: CurrentUser, response: Response):
    _private(response)
    return store.get_runtime(int(user["id"]), app_id)


@router.get("/api/mybot/micro-apps/{app_id}/history")
def version_history(
    app_id: str, user: CurrentUser, response: Response,
    before_version: Annotated[int | None, Query(ge=1, le=2_147_483_647)] = None,
    limit: Annotated[int, Query(ge=1, le=store.VERSION_HISTORY_MAX_PAGE_SIZE)] = 20,
):
    _private(response)
    return store.list_version_history(int(user["id"]), app_id, before_version=before_version, limit=limit)


@router.delete("/api/mybot/micro-apps/{app_id}")
def delete(app_id: str, user: CurrentUser):
    store.delete_app(int(user["id"]), app_id)
    return {"ok": True}


@router.post("/api/mybot/micro-apps/{app_id}/share")
def create_share(app_id: str, user: CurrentUser, response: Response):
    _private(response)
    return store.create_share(int(user["id"]), app_id)


@router.delete("/api/mybot/micro-apps/{app_id}/share")
def revoke_share(app_id: str, user: CurrentUser):
    store.revoke_share(int(user["id"]), app_id)
    return {"ok": True}


@router.get("/api/public/micro-apps/{token}")
def public_runtime(token: str, response: Response):
    response.headers.update(PUBLIC_HEADERS)
    result = store.public_runtime(token, admit_open=True)
    store.audit_public_open(token)
    return result


async def _data(body: DataIn, admit, *identity) -> dict:
    permission = permission_for(body.method)

    def validate():
        if permission in {"quote", "basic_analysis"}:
            _stock_params(body.params)
        else:
            from .micro_research_external import validate_external_params
            validate_external_params(body.method, body.params)

    # The store validates after checking access but before consuming quota.
    # The callback must perform only local parameter checks.
    await asyncio.to_thread(admit, *identity, permission, validate=validate)
    result = await query_public_data(body.method, body.params)
    return {"method": body.method, "data": result}


@router.post("/api/mybot/micro-apps/{app_id}/data")
async def owner_data(app_id: str, body: DataIn, user: CurrentUser, response: Response):
    uid = int(user["id"])
    _private(response)
    return await _data(body, store.admit_owner_data, uid, app_id)


@router.post("/api/mybot/micro-apps/{app_id}/runs/{run_id}/data")
async def candidate_data(app_id: str, run_id: str, body: DataIn, user: CurrentUser, response: Response):
    _private(response)
    return await _data(body, store.admit_candidate_data, int(user["id"]), app_id, run_id)


@router.post("/api/mybot/micro-apps/{app_id}/versions/{version}/data")
async def version_data(app_id: str, version: int, body: DataIn, user: CurrentUser, response: Response):
    _private(response)
    return await _data(body, store.admit_version_data, int(user["id"]), app_id, version)


@router.post("/api/public/micro-apps/{token}/data")
async def public_data(token: str, body: DataIn, response: Response):
    response.headers.update(PUBLIC_HEADERS)
    return await _data(body, store.admit_public_data, token)
