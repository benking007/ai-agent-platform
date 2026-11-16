"""Cached database readiness, separate from HTTP process liveness.

Exactly one probe runs at a time, off the event loop with short DB timeouts.
Requests only read the latest result; an overdue probe fails closed instead of
starting more connections or queuing one database query per health request.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager, closing
import sqlite3
import time
from pathlib import Path

from fastapi.responses import JSONResponse


def probe_database():
    from app import config
    if config.DB_ENGINE == 'mysql':
        import pymysql
        from app.db_engine import _connect_kwargs
        options = {**_connect_kwargs(config), 'connect_timeout': 1, 'read_timeout': 1, 'write_timeout': 1}
        conn = pymysql.connect(**options)
        try:
            with conn.cursor() as cursor: cursor.execute('SELECT 1 FROM invstbot_harness_run LIMIT 0')
        finally: conn.close()
    else:
        # A probe must not create a missing database as a side effect.
        path = Path(config.DB_PATH).resolve().as_uri() + '?mode=ro'
        with closing(sqlite3.connect(path, uri=True, timeout=.5)) as conn:
            conn.execute('SELECT 1 FROM invstbot_harness_run LIMIT 0')
    return True


class ReadinessProbe:
    def __init__(self, probe=None, *, interval=2, max_age=6, clock=time.monotonic):
        self.probe, self.interval, self.max_age, self.clock = probe or probe_database, interval, max_age, clock
        self.checked_at = None; self.healthy = False; self.last_error = 'NOT_CHECKED'

    async def check(self):
        try:
            self.healthy = await asyncio.to_thread(self.probe) is True
            self.last_error = None if self.healthy else 'DATABASE_UNAVAILABLE'
        except Exception:
            self.healthy = False; self.last_error = 'DATABASE_UNAVAILABLE'
        self.checked_at = self.clock()

    async def run(self):
        while True:
            await self.check()
            await asyncio.sleep(self.interval)

    def snapshot(self):
        age = None if self.checked_at is None else max(0, self.clock()-self.checked_at)
        healthy = self.healthy and age is not None and age <= self.max_age
        return {'ready': bool(healthy), 'database': 'ready' if healthy else 'unavailable',
            'sample_age_seconds': round(age, 3) if age is not None else None,
            'reason_code': None if healthy else 'PROBE_STALE' if age is not None and age > self.max_age else self.last_error}


def install_readiness(application):
    from app.service_role import current_role
    if current_role() != 'api': return
    original = application.router.lifespan_context
    probe = ReadinessProbe()
    application.state.database_readiness = probe

    @asynccontextmanager
    async def lifespan(app):
        async with original(app):
            await probe.check()
            task = asyncio.create_task(probe.run(), name='invstbot-database-readiness')
            try: yield
            finally:
                task.cancel(); await asyncio.gather(task, return_exceptions=True)
    application.router.lifespan_context = lifespan

    @application.get('/api/health/ready', include_in_schema=False)
    async def ready():
        body = probe.snapshot()
        return JSONResponse(body, status_code=200 if body['ready'] else 503, headers={'Cache-Control':'no-store'})
