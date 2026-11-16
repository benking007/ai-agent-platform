import asyncio
import sqlite3
import time
from fastapi import FastAPI
import httpx
import pytest

from app import config
from invstbot_api.readiness import ReadinessProbe, probe_database, install_readiness


def test_probe_does_not_create_a_missing_sqlite_database(tmp_path, monkeypatch):
    path = tmp_path / 'missing.db'
    monkeypatch.setattr(config, 'DB_ENGINE', 'sqlite'); monkeypatch.setattr(config, 'DB_PATH', str(path))
    with pytest.raises(sqlite3.OperationalError): probe_database()
    assert not path.exists()


@pytest.mark.asyncio
async def test_cached_readiness_fails_closed_when_probe_is_stale_and_hides_errors():
    clock = [0]
    probe = ReadinessProbe(lambda: True, clock=lambda: clock[0])
    assert not probe.snapshot()['ready']
    await probe.check(); assert probe.snapshot()['ready']
    clock[0] = 10
    assert probe.snapshot()['reason_code'] == 'PROBE_STALE'
    def fail(): raise RuntimeError('private mysql password and host')
    probe.probe = fail
    await probe.check()
    assert probe.snapshot()['reason_code'] == 'DATABASE_UNAVAILABLE'
    assert 'password' not in str(probe.snapshot())


@pytest.mark.asyncio
async def test_slow_probe_never_blocks_loop_or_spawns_a_query_per_request():
    calls = []
    def slow(): calls.append(1); time.sleep(.15); return True
    probe = ReadinessProbe(slow, interval=1)
    task = asyncio.create_task(probe.run())
    await asyncio.sleep(.01)
    started = time.perf_counter()
    for _ in range(1000): assert not probe.snapshot()['ready']
    assert time.perf_counter()-started < .1
    await asyncio.sleep(.2)
    assert calls == [1] and probe.snapshot()['ready']
    task.cancel(); await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
async def test_api_cached_readiness_status_and_lifecycle(monkeypatch):
    monkeypatch.setenv('INVSTBOT_SERVICE_ROLE', 'api')
    monkeypatch.setattr('invstbot_api.readiness.probe_database', lambda: True)
    app = FastAPI(); install_readiness(app)
    app.state.database_readiness.probe = lambda: True
    async with app.router.lifespan_context(app):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url='http://lab') as client:
            good = await client.get('/api/health/ready')
            assert good.status_code == 200 and good.json()['ready']
            app.state.database_readiness.healthy = False
            bad = await client.get('/api/health/ready')
            assert bad.status_code == 503 and not bad.json()['ready']
            assert bad.headers['cache-control'] == 'no-store'
