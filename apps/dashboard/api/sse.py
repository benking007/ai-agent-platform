"""
SSE 实时推送 — 当前只发心跳，不做事件广播。

Note: an earlier version exposed `broadcast_event` and a /test endpoint that
iterated over connected clients but did nothing in the loop body — i.e. the
broadcast was a no-op. Removed because it implied a feature we don't ship.
If/when real push events land, plumb a per-client asyncio.Queue here and
`await q.put(...)` from publishers.
"""

import json, time, asyncio
from typing import AsyncGenerator

from fastapi import APIRouter, Request
from fastapi.responses import StreamingResponse

router = APIRouter(prefix="/api/sse", tags=["sse"])

_clients: set[int] = set()


@router.get("/events")
async def sse_events(request: Request):
    """SSE event stream — keep-alive heartbeat only for now."""
    client_id = id(request)

    async def event_generator() -> AsyncGenerator[str, None]:
        _clients.add(client_id)
        try:
            yield f"event: heartbeat\ndata: {json.dumps({'ts': time.time()})}\n\n"
            while True:
                if await request.is_disconnected():
                    break
                yield f"event: heartbeat\ndata: {json.dumps({'ts': time.time()})}\n\n"
                await asyncio.sleep(30)
        finally:
            _clients.discard(client_id)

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
