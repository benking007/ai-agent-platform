"""Safety-gate tests for the SW/ETF canonical migration script."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from scripts import migrate_sw_etf_wiring as migration


class _Connection:
    def __init__(self) -> None:
        self.closed = False

    def cursor(self):
        return SimpleNamespace()

    def close(self) -> None:
        self.closed = True


def test_default_invocation_is_read_only_precheck(monkeypatch, capsys):
    connection = _Connection()
    monkeypatch.setattr(migration, "get_connection", lambda: connection)
    monkeypatch.setattr(migration, "precheck", lambda _cur: {"gap": 2})
    monkeypatch.setattr(
        migration,
        "migrate",
        lambda *_args, **_kwargs: pytest.fail("default invocation attempted migration"),
    )

    assert migration.main([]) == 0
    assert '"gap": 2' in capsys.readouterr().out
    assert connection.closed is True


def test_apply_requires_explicit_confirmation(monkeypatch):
    monkeypatch.setattr(
        migration,
        "get_connection",
        lambda: pytest.fail("opened database before confirmation gate"),
    )

    with pytest.raises(SystemExit) as exc_info:
        migration.main(["--apply"])

    assert exc_info.value.code == 2


def test_confirmed_apply_commits_migration_path(monkeypatch):
    connection = _Connection()
    calls = []
    monkeypatch.setattr(migration, "get_connection", lambda: connection)
    monkeypatch.setattr(
        migration,
        "migrate",
        lambda conn, *, dry_run: calls.append((conn, dry_run))
        or {"committed": True},
    )

    assert migration.main(["--apply", "--confirm", "MIGRATE"]) == 0
    assert calls == [(connection, False)]
    assert connection.closed is True
