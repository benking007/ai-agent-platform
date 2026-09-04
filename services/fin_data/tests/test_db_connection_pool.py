from __future__ import annotations

from pathlib import Path
from unittest.mock import Mock

import pymysql
import pytest

from core import db_connection

PROFILE = (3, 7, 11)


class FakeCursor:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


class FakeConnection:
    def __init__(self) -> None:
        self.closed = False
        self.rollback_count = 0
        self.ping_count = 0
        self.fail_ping = False
        self.fail_rollback = False

    def cursor(self) -> FakeCursor:
        return FakeCursor()

    def ping(self, reconnect: bool = False) -> None:
        assert reconnect is False
        self.ping_count += 1
        if self.fail_ping:
            raise OSError("connection lost")

    def rollback(self) -> None:
        self.rollback_count += 1
        if self.fail_rollback:
            raise OSError("connection lost")

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def install_mock_pool(monkeypatch):
    pools: list[db_connection.MySQLConnectionPool] = []

    def install(*, max_size: int = 2, checkout_timeout: float = 0.01):
        created: list[FakeConnection] = []

        def fake_connect(**kwargs):
            conn = FakeConnection()
            created.append(conn)
            return conn

        connect_mock = Mock(side_effect=fake_connect)
        monkeypatch.setattr(pymysql, "connect", connect_mock)
        monkeypatch.setattr(db_connection, "is_mysql", lambda: True)
        pool = db_connection.MySQLConnectionPool(
            db_connection._open_mysql_raw,
            max_size=max_size,
            checkout_timeout=checkout_timeout,
        )
        monkeypatch.setattr(db_connection, "_mysql_pool", pool)
        pools.append(pool)
        return pool, created, connect_mock

    yield install

    for pool in pools:
        pool.close()


def _checkout():
    return db_connection.get_connection(
        connect_timeout=PROFILE[0],
        read_timeout=PROFILE[1],
        write_timeout=PROFILE[2],
    )


def test_checkout_and_return_are_paired_and_connection_is_reused(install_mock_pool):
    pool, created, connect_mock = install_mock_pool()

    first = _checkout()
    assert pool.checked_out_count == 1
    assert pool.idle_count == 0
    first.close()

    assert pool.checked_out_count == 0
    assert pool.idle_count == 1
    assert created[0].rollback_count == 1

    second = _checkout()
    assert second._conn is created[0]
    assert created[0].ping_count == 1
    second.close()

    assert connect_mock.call_count == 1
    assert pool.total_count == 1
    assert pool.checked_out_count == 0


def test_pool_enforces_connection_limit(install_mock_pool):
    pool, created, connect_mock = install_mock_pool(max_size=2)
    first = _checkout()
    second = _checkout()

    with pytest.raises(TimeoutError, match="max_size=2"):
        _checkout()

    assert connect_mock.call_count == 2
    assert len(created) == 2
    assert pool.total_count == 2
    first.close()
    second.close()
    assert pool.idle_count == 2


def test_pool_exhaustion_is_typed_and_exposes_wait_metrics(install_mock_pool):
    pool, _, _ = install_mock_pool(max_size=1, checkout_timeout=1)
    first = _checkout()

    with pytest.raises(db_connection.PoolExhaustedError, match="checked_out=1"):
        db_connection.get_connection(
            checkout_timeout=0.01,
            connect_timeout=PROFILE[0],
            read_timeout=PROFILE[1],
            write_timeout=PROFILE[2],
        )

    status = pool.status()
    assert status["total"] == 1
    assert status["idle"] == 0
    assert status["checked_out"] == 1
    assert status["checkout_wait"] == 0
    assert status["checkout_wait_count"] == 1
    assert status["checkout_timeout_count"] == 1
    assert status["checkout_wait_seconds"] > 0
    first.close()


def test_data_board_releases_metadata_and_failed_worker_leases(monkeypatch):
    from composite_routes import data_board

    leases = []

    class Cursor:
        def __init__(self, *, fail: bool) -> None:
            self.fail = fail
            self.sql = ""

        def execute(self, sql, _params=None):
            self.sql = sql
            if self.fail and "SELECT MAX" in sql:
                raise RuntimeError("query failed")

        def fetchall(self):
            if self.sql == "SHOW TABLES":
                return [{"table": "demo_table"}]
            return [{"t": "demo_table", "r": 1}]

        def fetchone(self):
            return {"d": None}

    class Lease:
        def __init__(self, *, fail: bool) -> None:
            self.closed = False
            self._cursor = Cursor(fail=fail)

        def cursor(self):
            return self._cursor

        def close(self):
            self.closed = True

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            self.close()

    def fake_get_connection():
        if leases:
            assert leases[0].closed is True
        lease = Lease(fail=bool(leases))
        leases.append(lease)
        return lease

    monkeypatch.setattr(data_board, "get_connection", fake_get_connection)
    monkeypatch.setattr(
        data_board, "_time_col_hint", lambda _table, _conn: "trade_date"
    )

    data_board._tables_section(benchmark=None)

    assert len(leases) == 2
    assert all(lease.closed for lease in leases)


def test_context_exception_returns_connection_and_broken_connection_is_rebuilt(
    install_mock_pool,
):
    pool, created, connect_mock = install_mock_pool()

    with pytest.raises(ValueError, match="boom"), _checkout():
        raise ValueError("boom")

    assert pool.checked_out_count == 0
    assert pool.idle_count == 1
    assert created[0].rollback_count == 1

    created[0].fail_ping = True
    replacement = _checkout()
    assert connect_mock.call_count == 2
    assert created[0].closed is True
    assert replacement._conn is created[1]

    created[1].fail_rollback = True
    replacement.close()
    assert created[1].closed is True
    assert pool.total_count == 0
    assert pool.checked_out_count == 0

    rebuilt = _checkout()
    assert rebuilt._conn is created[2]
    rebuilt.close()


def test_close_releases_idle_and_checked_out_connections(install_mock_pool):
    pool, created, _ = install_mock_pool(max_size=2)
    idle = _checkout()
    checked_out = _checkout()
    idle.close()

    pool.close()

    assert all(conn.closed for conn in created)
    assert pool.total_count == 0
    assert pool.idle_count == 0
    assert pool.checked_out_count == 0

    # 池已统一关闭，迟到的 lease.close() 是安全幂等操作。
    checked_out.close()
    with pytest.raises(RuntimeError, match="pool is closed"):
        _checkout()


def test_mysql_connect_is_centralized_in_db_connection():
    service_root = Path(__file__).resolve().parents[1]
    offenders = []
    for area in ("core", "jobs", "crawl", "scripts", "clients"):
        for path in (service_root / area).rglob("*.py"):
            if path == service_root / "core" / "db_connection.py":
                continue
            if "pymysql.connect(" in path.read_text(encoding="utf-8"):
                offenders.append(str(path.relative_to(service_root)))
    assert offenders == []
