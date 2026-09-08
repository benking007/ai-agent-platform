# -*- coding: utf-8 -*-
"""LoopBoundPool：per-event-loop httpx.AsyncClient 缓存池单元测试。"""
from __future__ import annotations

import asyncio
import unittest

import httpx

from app.http_pool import LoopBoundPool


def _factory() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=httpx.Timeout(5.0))


class TestLoopBoundPool(unittest.TestCase):

    def test_same_loop_reuses_client(self):
        pool = LoopBoundPool(_factory)

        async def run():
            c1 = pool.get()
            c2 = pool.get()
            self.assertIs(c1, c2)
            await pool.close()

        asyncio.run(run())

    def test_different_loops_get_different_clients(self):
        pool = LoopBoundPool(_factory)
        clients = []

        async def grab():
            clients.append(pool.get())
            await pool.close()

        asyncio.run(grab())
        asyncio.run(grab())
        self.assertEqual(len(clients), 2)
        self.assertIsNot(clients[0], clients[1])

    def test_close_removes_client(self):
        pool = LoopBoundPool(_factory)

        async def run():
            c = pool.get()
            self.assertFalse(c.is_closed)
            await pool.close()
            self.assertTrue(c.is_closed)
            c2 = pool.get()
            self.assertIsNot(c, c2)
            await pool.close()

        asyncio.run(run())

    def test_close_all(self):
        pool = LoopBoundPool(_factory)

        async def run():
            c = pool.get()
            await pool.close_all()
            self.assertTrue(c.is_closed)

        asyncio.run(run())

    def test_reset_for_tests_clears_cache(self):
        pool = LoopBoundPool(_factory)

        async def run():
            c1 = pool.get()
            pool.reset_for_tests()
            c2 = pool.get()
            self.assertIsNot(c1, c2)
            await pool.close_all()

        asyncio.run(run())

    def test_stale_client_replaced(self):
        pool = LoopBoundPool(_factory)

        async def run():
            c = pool.get()
            await c.aclose()
            self.assertTrue(c.is_closed)
            c2 = pool.get()
            self.assertIsNot(c, c2)
            self.assertFalse(c2.is_closed)
            await pool.close()

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
