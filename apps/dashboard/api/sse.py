"""SSE real-time events for the dashboard.

The quality aggregator publishes ``changed``, ``alert`` and ``recovered``
events into a small per-client queue. Heartbeats remain part of the protocol
so an idle connection is still observable by a reverse proxy.
"""

import asyncio
import json
import time
from collections.abc import AsyncGenerator

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

router = APIRouter(prefix="/api/sse", tags=["sse"])

_clients: dict[int, asyncio.Queue[tuple[str, dict]]] = {}


def _encode(event: str, payload: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, ensure_ascii=False, default=str)}\n\n"


def broadcast_event(event: str, payload: dict | None = None) -> int:
    """Queue an event for every connected client and return the fan-out count."""
    if event not in {"changed", "alert", "recovered"}:
        raise ValueError(f"unsupported SSE event: {event}")
    body = dict(payload or {})
    body.setdefault("event", event)
    body.setdefault("ts", time.time())
    delivered = 0
    for queue in list(_clients.values()):
        if queue.full():
            try:
                queue.get_nowait()
            except asyncio.QueueEmpty:
                pass
        try:
            queue.put_nowait((event, body))
            delivered += 1
        except asyncio.QueueFull:
            # A slow browser should not make the quality request fail.
            continue
    return delivered


@router.get("/events")
async def sse_events(request: Request):
    """SSE event stream with heartbeats and quality events."""
    client_id = id(request)
    queue: asyncio.Queue[tuple[str, dict]] = asyncio.Queue(maxsize=64)

    async def event_generator() -> AsyncGenerator[str, None]:
        _clients[client_id] = queue
        try:
            yield _encode("heartbeat", {"ts": time.time()})
            while True:
                if await request.is_disconnected():
                    break
                try:
                    event, payload = await asyncio.wait_for(queue.get(), timeout=30)
                except asyncio.TimeoutError:
                    if await request.is_disconnected():
                        break
                    yield _encode("heartbeat", {"ts": time.time()})
                else:
                    yield _encode(event, payload)
        finally:
            if _clients.get(client_id) is queue:
                _clients.pop(client_id, None)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/clients")
async def sse_clients():
    return {"clients": len(_clients)}
