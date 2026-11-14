"""FastAPI application: the versioned ``/api/v1`` surface plus the web UI."""
from __future__ import annotations

import asyncio
import json
import re
from contextlib import asynccontextmanager
from importlib import resources
from typing import Any

from fastapi import APIRouter, Depends, FastAPI, Header, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field, field_validator

from invstbot_contracts import (
    CONTRACT_HEADER,
    CONTRACT_VERSION,
    ApprovalMode,
    ModelRef,
    ProviderKind,
    ProviderPublic,
    key_hint,
)

from . import __version__
from .config import Settings
from .db import Conflict, Store, make_engine
from .market import HttpMarketData, MarketData, MockMarketData, UnknownSymbol, normalize_symbol
from .netguard import UnsafeURL, URLGuard
from .runtime import TOOL_POLICIES, RunService
from .security import SecretBox, TokenSigner, hash_password, verify_password

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


# -- request bodies -----------------------------------------------------------


class Credentials(BaseModel):
    email: str = Field(max_length=254)
    password: str = Field(min_length=8, max_length=256)

    @field_validator("email")
    @classmethod
    def _email(cls, value: str) -> str:
        value = value.strip().lower()
        if not _EMAIL_RE.match(value):
            raise ValueError("invalid email")
        return value


def _model_ref(value: str | None) -> str | None:
    if value in (None, ""):
        return None
    ModelRef.parse(value)
    return value


class SettingsBody(BaseModel):
    default_model_ref: str | None = None
    approval_mode: ApprovalMode | None = None

    @field_validator("default_model_ref")
    @classmethod
    def _ref(cls, value: str | None) -> str | None:
        return _model_ref(value)


class ProviderBody(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    base_url: str = Field(min_length=8, max_length=500)
    api_key: str | None = Field(default=None, max_length=4096)
    models: list[str] = Field(min_length=1, max_length=32)

    @field_validator("models")
    @classmethod
    def _models(cls, value: list[str]) -> list[str]:
        cleaned = [m.strip() for m in value if m and m.strip()]
        if not cleaned or any(len(m) > 128 for m in cleaned):
            raise ValueError("models must be 1-32 non-empty names")
        return list(dict.fromkeys(cleaned))


class BotBody(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    persona: str = Field(default="", max_length=8000)
    model_ref: str | None = None
    tool_policy_id: str = "assistant"
    approval_mode: ApprovalMode | None = None

    @field_validator("model_ref")
    @classmethod
    def _ref(cls, value: str | None) -> str | None:
        return _model_ref(value)

    @field_validator("tool_policy_id")
    @classmethod
    def _policy(cls, value: str) -> str:
        if value not in TOOL_POLICIES:
            raise ValueError(f"tool_policy_id must be one of {sorted(TOOL_POLICIES)}")
        return value


class BotPatch(BaseModel):
    name: str | None = Field(default=None, min_length=1, max_length=120)
    persona: str | None = Field(default=None, max_length=8000)
    model_ref: str | None = None
    tool_policy_id: str | None = None
    approval_mode: ApprovalMode | None = None

    @field_validator("model_ref")
    @classmethod
    def _ref(cls, value: str | None) -> str | None:
        return _model_ref(value)

    @field_validator("tool_policy_id")
    @classmethod
    def _policy(cls, value: str | None) -> str | None:
        if value is not None and value not in TOOL_POLICIES:
            raise ValueError(f"tool_policy_id must be one of {sorted(TOOL_POLICIES)}")
        return value


class WatchBody(BaseModel):
    symbol: str = Field(min_length=1, max_length=32)


class RunBody(BaseModel):
    message: str = Field(min_length=1, max_length=8000)
    model_ref: str | None = None

    @field_validator("model_ref")
    @classmethod
    def _ref(cls, value: str | None) -> str | None:
        return _model_ref(value)


class ApprovalBody(BaseModel):
    approved: bool


# -- serializers ----------------------------------------------------------------


def _user_view(user: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": user["id"],
        "email": user["email"],
        "default_model_ref": user["default_model_ref"],
        "approval_mode": user["approval_mode"],
    }


def _provider_view(row: dict[str, Any], box: SecretBox) -> dict[str, Any]:
    secret = box.decrypt(row["api_key_enc"]) if row["api_key_enc"] else None
    return ProviderPublic(
        id=row["id"],
        name=row["name"],
        kind=ProviderKind.OPENAI_COMPATIBLE,
        base_url=row["base_url"],
        models=tuple(row["models"]),
        has_key=bool(row["api_key_enc"]),
        key_hint=key_hint(secret),
    ).to_dict()


def _run_view(row: dict[str, Any], harness_handle: Any = None) -> dict[str, Any]:
    view = {k: row[k] for k in ("id", "bot_id", "trace_id", "surface", "trigger", "status",
                                "prompt", "answer", "error", "model_ref", "usage",
                                "created_at", "updated_at")}
    view["pending_approvals"] = (
        sorted(harness_handle.pending_approvals) if harness_handle is not None else []
    )
    return view


# -- application ------------------------------------------------------------------


def create_app(
    settings: Settings | None = None,
    *,
    market: MarketData | None = None,
    url_guard: URLGuard | None = None,
    http_transport: Any = None,
) -> FastAPI:
    settings = settings or Settings.from_env()
    store = Store(make_engine(settings.database_url))
    box = SecretBox(settings.encryption_key or settings.secret_key)
    signer = TokenSigner(settings.secret_key, settings.token_ttl_sec)
    guard = url_guard or URLGuard(allow_private=settings.allow_private_provider_urls)
    data = market or (HttpMarketData(settings.findata_url) if settings.findata_url else MockMarketData())
    service = RunService(settings=settings, store=store, market=data, secret_box=box,
                         url_guard=guard, http_transport=http_transport)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        store.create_schema()
        # Single-instance stack: anything left running belonged to a dead process.
        store.fail_unfinished_runs("server restarted before the run finished")
        yield
        await service.aclose()

    app = FastAPI(title="InvstBot (self-hosted)", version=__version__, lifespan=lifespan,
                  openapi_url="/api/v1/openapi.json", docs_url="/api/v1/docs")
    app.state.store, app.state.service, app.state.settings = store, service, settings
    if settings.cors_origins:
        app.add_middleware(CORSMiddleware, allow_origins=list(settings.cors_origins),
                           allow_methods=["*"], allow_headers=["*"])

    @app.middleware("http")
    async def contract_header(request: Request, call_next):
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers[CONTRACT_HEADER] = str(CONTRACT_VERSION)
        return response

    def current_user(authorization: str = Header(default="")) -> dict[str, Any]:
        scheme, _, token = authorization.partition(" ")
        user_id = signer.verify(token) if scheme.lower() == "bearer" else None
        user = store.get_user(user_id) if user_id else None
        if user is None:
            raise HTTPException(401, "not signed in")
        return user

    def owned_bot(bot_id: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
        bot = store.get_bot(user["id"], bot_id)
        if bot is None:
            raise HTTPException(404, "bot not found")
        return bot

    api = APIRouter(prefix="/api/v1")

    @api.get("/health")
    def health() -> dict[str, Any]:
        return {"ok": True, "contract": CONTRACT_VERSION, "version": __version__,
                "market": "http" if settings.findata_url else "mock"}

    def _session(user: dict[str, Any]) -> dict[str, Any]:
        return {"token": signer.issue(user["id"]), "user": _user_view(user)}

    @api.post("/auth/register", status_code=201)
    def register(body: Credentials) -> dict[str, Any]:
        if not settings.allow_registration:
            raise HTTPException(403, "registration is disabled on this server")
        try:
            user = store.create_user(body.email, hash_password(body.password))
        except Conflict:
            raise HTTPException(409, "email already registered") from None
        store.add_bot(user["id"], name="InvstBot", persona="", model_ref=None,
                      tool_policy_id="assistant", approval_mode=None)
        return _session(user)

    @api.post("/auth/login")
    def login(body: Credentials) -> dict[str, Any]:
        user = store.get_user_by_email(body.email)
        if user is None or not verify_password(body.password, user["password_hash"]):
            raise HTTPException(401, "wrong email or password")
        return _session(user)

    @api.get("/me")
    def me(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
        return {"user": _user_view(user), "tool_policies": sorted(TOOL_POLICIES),
                "approval_modes": [m.value for m in ApprovalMode]}

    @api.put("/settings")
    def put_settings(body: SettingsBody, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
        values = body.model_dump(exclude_unset=True)
        if "approval_mode" in values:
            values["approval_mode"] = (values["approval_mode"] or ApprovalMode.AUTO).value
        store.update_user_settings(user["id"], values)
        return _user_view(store.get_user(user["id"]))

    @api.get("/models")
    def models(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
        return {"items": service.available_models(user["id"]), "platform_default": settings.platform_model}

    @api.get("/providers")
    def list_providers(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
        return {"items": [_provider_view(row, box) for row in store.list_providers(user["id"])]}

    @api.post("/providers", status_code=201)
    def add_provider(body: ProviderBody, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
        try:
            base_url = guard.check(body.base_url)
        except UnsafeURL as exc:
            raise HTTPException(422, str(exc)) from None
        encrypted = box.encrypt(body.api_key) if body.api_key else None
        row = store.add_provider(user["id"], body.name.strip(), base_url, encrypted, body.models)
        return _provider_view(row, box)

    @api.delete("/providers/{provider_id}", status_code=204)
    def delete_provider(provider_id: str, user: dict[str, Any] = Depends(current_user)) -> None:
        if not store.delete_provider(user["id"], provider_id):
            raise HTTPException(404, "provider not found")

    @api.get("/bots")
    def list_bots(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
        return {"items": store.list_bots(user["id"])}

    @api.post("/bots", status_code=201)
    def add_bot(body: BotBody, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
        values = body.model_dump()
        values["approval_mode"] = body.approval_mode.value if body.approval_mode else None
        return store.add_bot(user["id"], **values)

    @api.patch("/bots/{bot_id}")
    def patch_bot(body: BotPatch, bot: dict[str, Any] = Depends(owned_bot)) -> dict[str, Any]:
        values = body.model_dump(exclude_unset=True)
        if "approval_mode" in values:
            values["approval_mode"] = values["approval_mode"].value if values["approval_mode"] else None
        if values.get("name") is None:
            values.pop("name", None)
        return store.update_bot(bot["user_id"], bot["id"], values)

    @api.delete("/bots/{bot_id}", status_code=204)
    def delete_bot(bot: dict[str, Any] = Depends(owned_bot)) -> None:
        store.delete_bot(bot["user_id"], bot["id"])

    @api.get("/instruments/search")
    async def search(q: str = "", limit: int = 10) -> dict[str, Any]:
        return {"items": await data.search(q, max(1, min(limit, 50)))}

    @api.get("/quotes/{symbol}")
    async def quote(symbol: str) -> dict[str, Any]:
        try:
            return await data.quote(symbol)
        except UnknownSymbol as exc:
            raise HTTPException(404, str(exc)) from None

    @api.get("/history/{symbol}")
    async def history(symbol: str, days: int = 30) -> dict[str, Any]:
        try:
            return {"symbol": normalize_symbol(symbol), "items": await data.history(symbol, days)}
        except UnknownSymbol as exc:
            raise HTTPException(404, str(exc)) from None

    @api.get("/watchlist")
    async def get_watchlist(user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
        items = []
        for symbol in await asyncio.to_thread(store.watchlist, user["id"]):
            try:
                items.append(await data.quote(symbol))
            except UnknownSymbol:
                items.append({"symbol": symbol, "error": "no data"})
        return {"items": items}

    @api.post("/watchlist", status_code=201)
    async def add_watch(body: WatchBody, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
        symbol = normalize_symbol(body.symbol)
        try:
            await data.quote(symbol)
        except UnknownSymbol as exc:
            raise HTTPException(404, str(exc)) from None
        await asyncio.to_thread(store.watch_add, user["id"], symbol)
        return {"symbol": symbol}

    @api.delete("/watchlist/{symbol}", status_code=204)
    def remove_watch(symbol: str, user: dict[str, Any] = Depends(current_user)) -> None:
        if not store.watch_remove(user["id"], normalize_symbol(symbol)):
            raise HTTPException(404, "symbol not in watchlist")

    @api.post("/bots/{bot_id}/runs", status_code=202)
    async def start_run(body: RunBody, bot: dict[str, Any] = Depends(owned_bot),
                        user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
        row = service.start(user=user, bot=bot, message=body.message, model_ref=body.model_ref)
        return _run_view(row, service.harness.get(row["id"]))

    @api.get("/bots/{bot_id}/runs")
    def list_runs(bot: dict[str, Any] = Depends(owned_bot)) -> dict[str, Any]:
        return {"items": [_run_view(r) for r in store.list_runs(bot["user_id"], bot["id"])]}

    def owned_run(run_id: str, user: dict[str, Any] = Depends(current_user)) -> dict[str, Any]:
        row = store.get_run(user["id"], run_id)
        if row is None:
            raise HTTPException(404, "run not found")
        return row

    @api.get("/runs/{run_id}")
    def get_run(row: dict[str, Any] = Depends(owned_run)) -> dict[str, Any]:
        return _run_view(row, service.harness.get(row["id"]))

    @api.get("/runs/{run_id}/events")
    async def run_events(row: dict[str, Any] = Depends(owned_run), after: int = 0,
                         last_event_id: str | None = Header(default=None)) -> StreamingResponse:
        start = max(after, int(last_event_id) if (last_event_id or "").isdigit() else 0)

        async def body():
            async for event in service.stream(row["id"], start):
                if event.get("keepalive"):
                    yield ": keepalive\n\n"
                    continue
                payload = json.dumps(event, ensure_ascii=False, default=str)
                yield f"id: {event['seq']}\nevent: {event['kind']}\ndata: {payload}\n\n"

        return StreamingResponse(body(), media_type="text/event-stream",
                                 headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @api.post("/runs/{run_id}/cancel")
    async def cancel_run(row: dict[str, Any] = Depends(owned_run)) -> dict[str, Any]:
        return {"cancelled": service.harness.cancel(row["id"], "cancelled by user")}

    @api.post("/runs/{run_id}/approvals/{approval_id}")
    async def resolve_approval(approval_id: str, body: ApprovalBody,
                         row: dict[str, Any] = Depends(owned_run)) -> dict[str, Any]:
        if not service.harness.resolve_approval(row["id"], approval_id, body.approved):
            raise HTTPException(404, "no pending approval with that id")
        return {"approval_id": approval_id, "approved": body.approved}

    app.include_router(api)

    index_html = resources.files("invstbot_selfhost").joinpath("web/index.html").read_text("utf-8")

    @app.get("/", response_class=HTMLResponse, include_in_schema=False)
    def index() -> str:
        return index_html

    return app
