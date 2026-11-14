"""Storage: SQLAlchemy Core tables (SQLite by default, Postgres in compose)."""
from __future__ import annotations

import json
import time
import uuid
from typing import Any

from sqlalchemy import (
    BigInteger,
    Column,
    Integer,
    MetaData,
    String,
    Table,
    Text,
    UniqueConstraint,
    create_engine,
    delete,
    insert,
    select,
    update,
)
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError

metadata = MetaData()

users = Table(
    "users", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("email", String(254), nullable=False, unique=True),
    Column("password_hash", String(255), nullable=False),
    Column("default_model_ref", String(255)),
    Column("approval_mode", String(16), nullable=False, default="auto"),
    Column("created_at", BigInteger, nullable=False),
)

providers = Table(
    "providers", metadata,
    Column("id", String(64), primary_key=True),
    Column("user_id", Integer, nullable=False, index=True),
    Column("name", String(120), nullable=False),
    Column("base_url", String(500), nullable=False),
    Column("api_key_enc", Text),
    Column("models", Text, nullable=False),
    Column("created_at", BigInteger, nullable=False),
)

bots = Table(
    "bots", metadata,
    Column("id", String(64), primary_key=True),
    Column("user_id", Integer, nullable=False, index=True),
    Column("name", String(120), nullable=False),
    Column("persona", Text, nullable=False, default=""),
    Column("model_ref", String(255)),
    Column("tool_policy_id", String(64), nullable=False),
    Column("approval_mode", String(16)),
    Column("created_at", BigInteger, nullable=False),
)

watchlist = Table(
    "watchlist", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("user_id", Integer, nullable=False, index=True),
    Column("symbol", String(32), nullable=False),
    Column("created_at", BigInteger, nullable=False),
    UniqueConstraint("user_id", "symbol", name="uq_watchlist_user_symbol"),
)

runs = Table(
    "runs", metadata,
    Column("id", String(64), primary_key=True),
    Column("user_id", Integer, nullable=False, index=True),
    Column("bot_id", String(64), nullable=False, index=True),
    Column("trace_id", String(64), nullable=False),
    Column("surface", String(32), nullable=False),
    Column("trigger", String(16), nullable=False),
    Column("status", String(16), nullable=False),
    Column("prompt", Text, nullable=False),
    Column("answer", Text, nullable=False, default=""),
    Column("error", Text),
    Column("model_ref", String(255)),
    Column("usage", Text, nullable=False, default="{}"),
    Column("created_at", BigInteger, nullable=False),
    Column("updated_at", BigInteger, nullable=False),
)

run_events = Table(
    "run_events", metadata,
    Column("id", Integer, primary_key=True, autoincrement=True),
    Column("run_id", String(64), nullable=False, index=True),
    Column("seq", Integer, nullable=False),
    Column("kind", String(32), nullable=False),
    Column("ts_ms", BigInteger, nullable=False),
    Column("data", Text, nullable=False),
    UniqueConstraint("run_id", "seq", name="uq_run_events_seq"),
)


def now_ms() -> int:
    return int(time.time() * 1000)


def new_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:20]}"


def make_engine(url: str) -> Engine:
    kwargs: dict[str, Any] = {"future": True}
    if url.startswith("sqlite"):
        kwargs["connect_args"] = {"check_same_thread": False}
    return create_engine(url, **kwargs)


class Conflict(Exception):
    pass


class Store:
    def __init__(self, engine: Engine) -> None:
        self.engine = engine

    def create_schema(self) -> None:
        metadata.create_all(self.engine)

    def _one(self, query) -> dict[str, Any] | None:
        with self.engine.connect() as conn:
            row = conn.execute(query).mappings().first()
        return dict(row) if row else None

    def _all(self, query) -> list[dict[str, Any]]:
        with self.engine.connect() as conn:
            return [dict(row) for row in conn.execute(query).mappings()]

    def _write(self, statement) -> int:
        with self.engine.begin() as conn:
            return conn.execute(statement).rowcount

    # users
    def create_user(self, email: str, password_hash: str) -> dict[str, Any]:
        try:
            with self.engine.begin() as conn:
                result = conn.execute(
                    insert(users).values(
                        email=email, password_hash=password_hash, approval_mode="auto",
                        created_at=now_ms(),
                    )
                )
                user_id = result.inserted_primary_key[0]
        except IntegrityError:
            raise Conflict("email already registered") from None
        return self.get_user(user_id)

    def get_user(self, user_id: int) -> dict[str, Any] | None:
        return self._one(select(users).where(users.c.id == user_id))

    def get_user_by_email(self, email: str) -> dict[str, Any] | None:
        return self._one(select(users).where(users.c.email == email))

    def update_user_settings(self, user_id: int, values: dict[str, Any]) -> None:
        self._write(update(users).where(users.c.id == user_id).values(**values))

    # providers
    def add_provider(self, user_id: int, name: str, base_url: str, api_key_enc: str | None,
                     models: list[str]) -> dict[str, Any]:
        provider_id = new_id("prv")
        self._write(insert(providers).values(
            id=provider_id, user_id=user_id, name=name, base_url=base_url,
            api_key_enc=api_key_enc, models=json.dumps(models), created_at=now_ms(),
        ))
        return self.get_provider(user_id, provider_id)

    def get_provider(self, user_id: int, provider_id: str) -> dict[str, Any] | None:
        row = self._one(select(providers).where(
            providers.c.user_id == user_id, providers.c.id == provider_id))
        if row:
            row["models"] = json.loads(row["models"])
        return row

    def list_providers(self, user_id: int) -> list[dict[str, Any]]:
        rows = self._all(select(providers).where(providers.c.user_id == user_id)
                         .order_by(providers.c.created_at))
        for row in rows:
            row["models"] = json.loads(row["models"])
        return rows

    def delete_provider(self, user_id: int, provider_id: str) -> bool:
        return self._write(delete(providers).where(
            providers.c.user_id == user_id, providers.c.id == provider_id)) > 0

    # bots
    def add_bot(self, user_id: int, **values: Any) -> dict[str, Any]:
        bot_id = new_id("bot")
        self._write(insert(bots).values(id=bot_id, user_id=user_id, created_at=now_ms(), **values))
        return self.get_bot(user_id, bot_id)

    def get_bot(self, user_id: int, bot_id: str) -> dict[str, Any] | None:
        return self._one(select(bots).where(bots.c.user_id == user_id, bots.c.id == bot_id))

    def list_bots(self, user_id: int) -> list[dict[str, Any]]:
        return self._all(select(bots).where(bots.c.user_id == user_id).order_by(bots.c.created_at))

    def update_bot(self, user_id: int, bot_id: str, values: dict[str, Any]) -> dict[str, Any] | None:
        if values:
            self._write(update(bots).where(bots.c.user_id == user_id, bots.c.id == bot_id)
                        .values(**values))
        return self.get_bot(user_id, bot_id)

    def delete_bot(self, user_id: int, bot_id: str) -> bool:
        return self._write(delete(bots).where(bots.c.user_id == user_id, bots.c.id == bot_id)) > 0

    # watchlist
    def watchlist(self, user_id: int) -> list[str]:
        rows = self._all(select(watchlist.c.symbol).where(watchlist.c.user_id == user_id)
                         .order_by(watchlist.c.created_at, watchlist.c.id))
        return [row["symbol"] for row in rows]

    def watch_add(self, user_id: int, symbol: str) -> bool:
        try:
            self._write(insert(watchlist).values(user_id=user_id, symbol=symbol, created_at=now_ms()))
        except IntegrityError:
            return False
        return True

    def watch_remove(self, user_id: int, symbol: str) -> bool:
        return self._write(delete(watchlist).where(
            watchlist.c.user_id == user_id, watchlist.c.symbol == symbol)) > 0

    # runs
    def create_run(self, **values: Any) -> None:
        ts = now_ms()
        self._write(insert(runs).values(created_at=ts, updated_at=ts, answer="", usage="{}", **values))

    def update_run(self, run_id: str, **values: Any) -> None:
        if "usage" in values and not isinstance(values["usage"], str):
            values["usage"] = json.dumps(values["usage"])
        self._write(update(runs).where(runs.c.id == run_id).values(updated_at=now_ms(), **values))

    def get_run(self, user_id: int, run_id: str) -> dict[str, Any] | None:
        row = self._one(select(runs).where(runs.c.user_id == user_id, runs.c.id == run_id))
        if row:
            row["usage"] = json.loads(row["usage"] or "{}")
        return row

    def list_runs(self, user_id: int, bot_id: str, limit: int = 50) -> list[dict[str, Any]]:
        rows = self._all(select(runs).where(runs.c.user_id == user_id, runs.c.bot_id == bot_id)
                         .order_by(runs.c.created_at.desc()).limit(limit))
        for row in rows:
            row["usage"] = json.loads(row["usage"] or "{}")
        return list(reversed(rows))

    def recent_exchanges(self, user_id: int, bot_id: str, limit: int) -> list[dict[str, Any]]:
        return [
            row for row in self.list_runs(user_id, bot_id, limit=limit)
            if row["status"] in {"completed", "partial"} and row["answer"]
        ]

    def fail_unfinished_runs(self, reason: str) -> int:
        live = ("queued", "running", "waiting_user", "paused", "finalizing")
        return self._write(update(runs).where(runs.c.status.in_(live))
                           .values(status="failed", error=reason, updated_at=now_ms()))

    def add_event(self, run_id: str, seq: int, kind: str, ts_ms: int, data: dict[str, Any]) -> None:
        self._write(insert(run_events).values(
            run_id=run_id, seq=seq, kind=kind, ts_ms=ts_ms,
            data=json.dumps(data, ensure_ascii=False, default=str),
        ))

    def events(self, run_id: str, after_seq: int = 0) -> list[dict[str, Any]]:
        rows = self._all(select(run_events).where(
            run_events.c.run_id == run_id, run_events.c.seq > after_seq).order_by(run_events.c.seq))
        for row in rows:
            row["data"] = json.loads(row["data"])
        return rows
