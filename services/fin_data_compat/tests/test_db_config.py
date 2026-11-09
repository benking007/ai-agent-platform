"""Gateway/operator database selection never guesses and never silently falls back to SQLite."""
import importlib.util
import os
import sqlite3
import time
import uuid
from pathlib import Path

import pytest

from compat.config import SERVICE_ROOT, Settings
from compat.store import Store

DB_KEYS = ("COMPAT_DB_ENGINE", "COMPAT_DB_NAME", "COMPAT_DB_HOST", "COMPAT_DB_PORT", "COMPAT_DB_USER",
           "COMPAT_DB_PASSWORD", "COMPAT_AUTO_MIGRATE", "DB_TYPE", "DB_BACKEND", "DB_HOST", "DB_PORT", "DB_USER",
           "DB_PASSWORD", "DB_NAME", "PLATFORM_DB_NAME", "PLATFORM_DB_HOST", "PLATFORM_DB_PORT",
           "PLATFORM_DB_USER", "PLATFORM_DB_PASSWORD")


@pytest.fixture
def env():
    saved = dict(os.environ)
    for key in DB_KEYS:
        os.environ.pop(key, None)
    yield os.environ
    os.environ.clear()
    os.environ.update(saved)


@pytest.fixture
def manage(tmp_path, monkeypatch):
    """scripts/manage.py with its .env lookup pointed at an empty directory."""
    spec = importlib.util.spec_from_file_location("compat_manage", SERVICE_ROOT / "scripts" / "manage.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "ROOT", tmp_path / "service")

    def run(*argv):
        monkeypatch.setattr("sys.argv", ["manage.py", *argv])
        try:
            module.main()
        except SystemExit as exc:
            return exc.code or 0
        return 0
    run.module = module
    return run


@pytest.mark.parametrize("key", ["DB_TYPE", "DB_BACKEND"])
def test_shared_mysql_switch_without_compat_engine_fails_fast(env, tmp_path, monkeypatch, key):
    monkeypatch.chdir(tmp_path)
    env[key] = "MySQL"
    with pytest.raises(ValueError, match="COMPAT_DB_ENGINE is unset"):
        Settings.from_env()
    assert not list(tmp_path.rglob("*.sqlite3"))


def test_mysql_engine_requires_explicit_database_name(env):
    env["COMPAT_DB_ENGINE"] = "mysql"
    with pytest.raises(ValueError, match="COMPAT_DB_NAME"):
        Settings.from_env()
    env["COMPAT_DB_NAME"] = "data/platform.sqlite3"
    with pytest.raises(ValueError, match="not a file path"):
        Settings.from_env()
    env["COMPAT_DB_NAME"] = "financial_open_platform"
    settings = Settings.from_env()
    assert (settings.database_engine, settings.database, settings.auto_migrate) == ("mysql", "financial_open_platform", False)


def test_sqlite_path_is_absolute_and_never_auto_migrates_in_mysql_environment(env):
    settings = Settings.from_env()
    assert settings.database == str(SERVICE_ROOT / "data" / "platform.sqlite3")
    assert settings.auto_migrate is True
    env["COMPAT_DB_NAME"] = "data/other.sqlite3"
    assert Settings.from_env().database == str(SERVICE_ROOT / "data" / "other.sqlite3")
    env["COMPAT_DB_ENGINE"] = "sqlite"
    env["DB_TYPE"] = "mysql"
    explicit = Settings.from_env()
    assert explicit.database_engine == "sqlite" and Path(explicit.database).is_absolute()
    assert explicit.auto_migrate is False


def test_manage_requires_platform_database_name_without_probing(env, manage, capsys, monkeypatch):
    import pymysql

    def forbidden(**_):
        raise AssertionError("manage.py must not connect to discover a database name")
    monkeypatch.setattr(pymysql, "connect", forbidden)
    env.update(DB_TYPE="mysql", DB_HOST="127.0.0.1", DB_USER="u", DB_NAME="fin_data")
    assert manage("prune-diagnostics", "--dry-run") == 2
    assert "requires COMPAT_DB_NAME (or PLATFORM_DB_NAME)" in capsys.readouterr().err


def test_manage_uses_compose_platform_database_settings(env, manage):
    env.update(DB_TYPE="mysql", PLATFORM_DB_NAME="financial_open_platform", PLATFORM_DB_HOST="10.0.0.10",
               PLATFORM_DB_USER="gateway", DB_HOST="10.9.9.9", DB_USER="findata", DB_PASSWORD="pw")
    manage.module._prepare_operator_env()
    settings = Settings.from_env()
    assert (settings.database_engine, settings.database) == ("mysql", "financial_open_platform")
    assert (settings.mysql_host, settings.mysql_user, settings.mysql_password) == ("10.0.0.10", "gateway", "pw")
    assert settings.auto_migrate is False


def _seed_outcomes(store, ages_days):
    with store.transaction() as conn:
        for age in ages_days:
            conn.execute("INSERT INTO request_outcomes VALUES(?,?,?,?,?,?,?,?)",
                         (uuid.uuid4().hex, None, "api-001", "findata", 200, 0, 1000, time.time() - age * 86400))


def _count(path):
    with sqlite3.connect(path) as conn:
        return conn.execute("SELECT COUNT(*) FROM request_outcomes").fetchone()[0]


def test_prune_refuses_missing_or_unmigrated_sqlite(env, manage, tmp_path, capsys):
    missing = tmp_path / "data" / "platform.sqlite3"
    missing.parent.mkdir()
    env.update(COMPAT_DB_ENGINE="sqlite", COMPAT_DB_NAME=str(missing))
    assert manage("prune-diagnostics", "--days", "30") == 1
    assert "does not exist" in capsys.readouterr().err
    assert not missing.exists()
    missing.touch()
    assert manage("prune-diagnostics", "--days", "30", "--dry-run") == 1
    assert "schema is not ready" in capsys.readouterr().err
    assert missing.stat().st_size == 0


def test_prune_dry_run_reports_target_and_counts_then_deletes(env, manage, tmp_path, capsys):
    path = tmp_path / "platform.sqlite3"
    env.update(COMPAT_DB_ENGINE="sqlite", COMPAT_DB_NAME=str(path))
    store = Store(Settings.from_env())
    store.initialize()
    _seed_outcomes(store, [40, 35, 1])
    assert manage("prune-diagnostics", "--days", "30", "--dry-run") == 0
    out = capsys.readouterr().out
    assert f"engine=sqlite database={path} table=request_outcomes" in out
    assert "dry-run: 3 rows in request_outcomes, 2 older than 30 days" in out
    assert _count(path) == 3
    assert manage("prune-diagnostics", "--days", "30") == 0
    assert "Deleted 2 of 3 raw diagnostic traces" in capsys.readouterr().out
    assert _count(path) == 1


@pytest.fixture
def mysql_env(env):
    host = os.getenv("COMPAT_TEST_MYSQL_HOST")
    if not host:
        pytest.skip("Set COMPAT_TEST_MYSQL_HOST for isolated database checks")
    name = os.getenv("COMPAT_TEST_MYSQL_DATABASE", "fin_data_open_test")
    if not name.endswith("_test"):
        pytest.fail("MySQL checks require a database ending in _test")
    env.update(COMPAT_DB_ENGINE="mysql", COMPAT_DB_HOST=host, COMPAT_DB_PORT=os.getenv("COMPAT_TEST_MYSQL_PORT", "3306"),
               COMPAT_DB_USER=os.getenv("COMPAT_TEST_MYSQL_USER", "root"),
               COMPAT_DB_PASSWORD=os.getenv("COMPAT_TEST_MYSQL_PASSWORD", ""), COMPAT_DB_NAME=name)
    return env


def test_mysql_prune_dry_run_and_wrong_database(mysql_env, manage, capsys):
    store = Store(Settings.from_env())
    store.initialize()
    _seed_outcomes(store, [400, 400])
    assert manage("prune-diagnostics", "--days", "365", "--dry-run") == 0
    out = capsys.readouterr().out
    assert f"engine=mysql host={mysql_env['COMPAT_DB_HOST']}:{mysql_env['COMPAT_DB_PORT']}" in out
    assert f"database={mysql_env['COMPAT_DB_NAME']} table=request_outcomes" in out
    with store.transaction() as conn:
        old = conn.execute("SELECT COUNT(*) AS n FROM request_outcomes WHERE recorded_at<?",
                           (time.time() - 365 * 86400,)).fetchone()["n"]
    assert old >= 2 and f"{old} older than 365 days" in out
    assert manage("prune-diagnostics", "--days", "365") == 0
    assert f"Deleted {old} of" in capsys.readouterr().out
    mysql_env["COMPAT_DB_NAME"] = "fin_data_missing_" + uuid.uuid4().hex[:8] + "_test"
    assert manage("prune-diagnostics", "--days", "30", "--dry-run") == 1
    assert "prune-diagnostics refused" in capsys.readouterr().err
