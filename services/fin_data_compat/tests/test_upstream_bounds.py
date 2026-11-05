"""Large source answers stop streaming early and release the connection."""
import asyncio

import httpx
import pytest

from compat.config import Settings
from compat.errors import APIError
from compat.upstream import Upstreams


def test_large_provider_body_is_not_fully_buffered_or_drained():
    class Body(httpx.AsyncByteStream):
        def __init__(self):
            self.chunks = 0
            self.closed = False

        async def __aiter__(self):
            for _ in range(1000):
                self.chunks += 1
                yield b"x" * 65536

        async def aclose(self):
            self.closed = True

    async def run():
        body = Body()
        client = httpx.AsyncClient(transport=httpx.MockTransport(
            lambda _: httpx.Response(200, stream=body)))
        upstream = Upstreams(Settings(), client)
        try:
            with pytest.raises(APIError) as failure:
                await upstream._json("GET", "https://fixed-source.example/data")
            assert failure.value.code == 50302
            assert body.chunks < 65
            assert body.closed
        finally:
            await upstream.close()

    asyncio.run(run())
