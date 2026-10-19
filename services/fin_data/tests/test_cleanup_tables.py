"""cleanup_tables：OPTIMIZE 断连不级联，降频，以及 dry-run / apply 文案。"""

from __future__ import annotations

import importlib.util
import json
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SUNDAY = datetime(2026, 10, 18, 3, 0, 0)
MONDAY = datetime(2026, 10, 19, 3, 0, 0)


def _load_cleanup():
    path = ROOT / "scripts" / "cleanup_tables.py"
    spec = importlib.util.spec_from_file_location(
        "cleanup_tables_optimize_under_test", path
    )
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class _Cursor:
    def __init__(self, conn):
        self.conn = conn
        self.sql: list[str] = []
        self.rowcount = 0
        self._kind = ""

    def execute(self, sql, params=None):
        if self.conn.poisoned:
            raise RuntimeError("InterfaceError(0, '')")
        self.sql.append(sql)
        lowered = sql.lower()
        if "information_schema" in lowered:
            self._kind = "frag"
            self.rowcount = 0
            return
        if sql.startswith("SELECT COUNT"):
            self._kind = "old" if "WHERE" in sql else "total"
            if self._kind == "old":
                self.conn.remaining = self.conn.old
            self.rowcount = 0
            return
        if sql.startswith("DELETE"):
            deleted = min(self.conn.batch, self.conn.remaining)
            self.conn.remaining -= deleted
            self.rowcount = deleted
            self._kind = "delete"
            return
        if sql.startswith("OPTIMIZE"):
            self.conn.saw_optimize = True
            self.conn.poisoned = True
            raise RuntimeError("(2013, 'Lost connection to MySQL server during query')")
        raise AssertionError(sql)

    def fetchone(self):
        if self._kind == "total":
            return {"n": self.conn.total}
        if self._kind == "old":
            return {"n": self.conn.old}
        if self._kind == "frag":
            if self.conn.fragment is None:
                return None
            free, data, index = self.conn.fragment
            return {
                "data_free": free,
                "data_length": data,
                "index_length": index,
            }
        raise AssertionError(self._kind)

    def fetchall(self):
        return []

    def close(self):
        return None

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False


class _Conn:
    def __init__(self, *, fragment=(500, 400, 100), old=4, total=10, fail_ping_after=None):
        self.fragment = fragment
        self.old = old
        self.total = total
        self.batch = 2_000
        self.remaining = old
        self.fail_ping_after = fail_ping_after
        self.cursor_obj = _Cursor(self)
        self.commits = 0
        self.closed = False
        self.pings = 0
        self.poisoned = False
        self.saw_optimize = False

    def cursor(self):
        return self.cursor_obj

    def commit(self):
        self.commits += 1

    def ping(self, reconnect=True):
        assert reconnect is True
        self.pings += 1
        if self.fail_ping_after is not None and self.pings > self.fail_ping_after:
            raise RuntimeError("InterfaceError(0, '')")

    def close(self):
        self.closed = True


class _OptCursor:
    def __init__(self, conn):
        self.conn = conn

    def execute(self, sql, params=None):
        self.conn.sql.append(sql)
        if not sql.startswith("OPTIMIZE"):
            raise AssertionError(sql)
        if self.conn.should_fail:
            raise RuntimeError("(2013, 'Lost connection to MySQL server during query')")

    def fetchall(self):
        self.conn.fetched = True
        return []

    def close(self):
        self.conn.cursor_closed = True


class _OptConn:
    def __init__(self, *, should_fail, read_timeout, write_timeout):
        self.should_fail = should_fail
        self.read_timeout = read_timeout
        self.write_timeout = write_timeout
        self.sql: list[str] = []
        self.closed = False
        self.cursor_closed = False
        self.fetched = False

    def cursor(self):
        return _OptCursor(self)

    def close(self):
        self.closed = True


class _Harness:
    def __init__(
        self,
        *,
        fragment=(500, 400, 100),
        fail_first_optimize=False,
        fail_ping_after=None,
    ):
        self.fragment = fragment
        self.fail_first_optimize = fail_first_optimize
        self.fail_ping_after = fail_ping_after
        self.main: list[_Conn] = []
        self.opt: list[_OptConn] = []
        self.calls: list[dict] = []

    def install(self, monkeypatch, mod, when: datetime):
        monkeypatch.setattr(mod, "_now", lambda: when)
        monkeypatch.setattr(mod, "db_password", lambda: "secret")
        monkeypatch.setattr(mod, "get_connection", self.get_connection)
        monkeypatch.setattr(mod, "BATCH_PAUSE_SECONDS", 0)

    def get_connection(self, *args, **kwargs):
        self.calls.append(dict(kwargs))
        if "read_timeout" in kwargs:
            conn = _OptConn(
                should_fail=self.fail_first_optimize and not self.opt,
                read_timeout=kwargs["read_timeout"],
                write_timeout=kwargs.get("write_timeout"),
            )
            self.opt.append(conn)
            return conn
        conn = _Conn(
            fragment=self.fragment,
            fail_ping_after=self.fail_ping_after if not self.main else None,
        )
        self.main.append(conn)
        return conn


def _config(tmp_path: Path) -> Path:
    cfg = {
        "tables": {
            "emo_mover_interpret": {
                "column": "date",
                "type": "date_str",
                "retention_days": 30,
            },
            "cron_logs": {
                "column": "started_at",
                "type": "iso_str",
                "retention_days": 30,
            },
        }
    }
    path = tmp_path / "cleanup_config.json"
    path.write_text(json.dumps(cfg), encoding="utf-8")
    return path


def _run(mod, monkeypatch, tmp_path, argv, *, when=SUNDAY, harness=None):
    harness = harness or _Harness()
    harness.install(monkeypatch, mod, when)
    return harness, mod.main(["--config", str(_config(tmp_path)), *argv])


def test_fragment_ratio_and_sunday_window():
    mod = _load_cleanup()
    assert mod.fragment_ratio(20, 80, 20) == 0.2
    assert mod.fragment_ratio(None, 10, None) == 0
    assert mod.fragment_ratio(5, 0, 0) is None
    assert mod.fragment_ratio("bad", 1, 1) is None
    assert mod.optimize_window_open(disabled=False, force=False, now=SUNDAY) is True
    assert mod.optimize_window_open(disabled=False, force=False, now=MONDAY) is False
    assert mod.optimize_window_open(disabled=False, force=True, now=MONDAY) is True
    assert mod.optimize_window_open(disabled=True, force=True, now=SUNDAY) is False


def test_read_fragment_ratio_accepts_dict_and_tuple():
    mod = _load_cleanup()

    class Cur:
        def __init__(self, row):
            self.row = row
            self.params = None

        def execute(self, sql, params=None):
            self.params = params

        def fetchone(self):
            return self.row

        def __enter__(self):
            return self

        def __exit__(self, *_args):
            return False

    class Conn:
        def __init__(self, row):
            self.cur = Cur(row)

        def cursor(self):
            return self.cur

    upper = Conn({"DATA_FREE": 25, "DATA_LENGTH": 50, "INDEX_LENGTH": 50})
    assert mod.read_fragment_ratio(upper, "emo_mover_interpret") == 0.25
    assert upper.cur.params[1] == "emo_mover_interpret"
    assert mod.read_fragment_ratio(Conn((25, 50, 50)), "t") == 0.25
    assert mod.read_fragment_ratio(Conn(None), "t") is None


def test_fragment_threshold_is_inclusive(monkeypatch):
    mod = _load_cleanup()
    calls = []
    monkeypatch.setattr(
        mod, "run_optimize_table", lambda table, timeout: calls.append((table, timeout))
    )

    def run(ratio):
        monkeypatch.setattr(mod, "read_fragment_ratio", lambda conn, table: ratio)
        out = {}
        mod._optimize_after_delete(
            object(),
            out,
            "emo_mover_interpret",
            read_timeout=600,
            fragment_threshold=0.2,
        )
        return out

    hit = run(0.2)
    assert hit["optimized"] is True
    assert calls == [("emo_mover_interpret", 600)]
    missed = run(0.1999)
    assert missed.get("optimized") is not True
    assert "optimize_skipped" in missed
    assert len(calls) == 1
    unknown = run(None)
    assert "unknown" in unknown["optimize_skipped"]
    assert len(calls) == 1


def test_fragment_lookup_failure_skips_optimize(monkeypatch):
    mod = _load_cleanup()

    def explode(*_args, **_kwargs):
        raise AssertionError("should not optimize")

    monkeypatch.setattr(mod, "run_optimize_table", explode)

    def boom(_conn, _table):
        raise RuntimeError("(2013, 'Lost connection')")

    monkeypatch.setattr(mod, "read_fragment_ratio", boom)
    out = {}
    mod._optimize_after_delete(
        object(),
        out,
        "emo_mover_interpret",
        read_timeout=600,
        fragment_threshold=0.2,
    )
    assert "optimized" not in out
    assert "2013" in out["optimize_error"]


def test_optimize_2013_does_not_fail_later_tables(monkeypatch, capsys, tmp_path):
    mod = _load_cleanup()
    harness = _Harness(fail_first_optimize=True, fragment=(500, 400, 100))
    harness, rc = _run(mod, monkeypatch, tmp_path, ["--apply"], harness=harness)
    out = capsys.readouterr().out

    assert rc == 0
    assert "failures: 0" in out
    assert "❌" not in out
    assert "[delete]" in out
    assert "would-delete" not in out
    assert "rows_old (to-delete): 8" in out
    assert "2013" in out
    assert "optimized" in out

    assert len(harness.main) == 1
    main = harness.main[0]
    assert main.saw_optimize is False
    assert main.poisoned is False
    deletes = [sql for sql in main.cursor_obj.sql if sql.startswith("DELETE")]
    assert any("emo_mover_interpret" in sql for sql in deletes)
    assert any("cron_logs" in sql for sql in deletes)

    assert len(harness.opt) == 2
    assert all(conn.closed and conn.cursor_closed for conn in harness.opt)
    assert "emo_mover_interpret" in harness.opt[0].sql[0]
    assert harness.opt[0].fetched is False
    assert "cron_logs" in harness.opt[1].sql[0]
    assert harness.opt[1].fetched is True
    assert harness.opt[0].read_timeout == 600
    assert harness.opt[0].write_timeout == 600
    assert "read_timeout" not in harness.calls[0]
    assert harness.calls[1]["read_timeout"] == 600
    assert harness.calls[1]["password"] == "secret"


def test_weekday_skips_optimize_unless_forced(monkeypatch, capsys, tmp_path):
    mod = _load_cleanup()
    harness, rc = _run(
        mod, monkeypatch, tmp_path, ["--apply"], when=MONDAY, harness=_Harness()
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert harness.opt == []
    assert "not Sunday" in out
    assert not any("information_schema" in sql.lower() for sql in harness.main[0].cursor_obj.sql)
    assert any(sql.startswith("DELETE") for sql in harness.main[0].cursor_obj.sql)

    forced = _Harness()
    forced, rc = _run(
        mod,
        monkeypatch,
        tmp_path,
        ["--apply", "--optimize"],
        when=MONDAY,
        harness=forced,
    )
    assert rc == 0
    assert len(forced.opt) == 2
    assert forced.opt[0].read_timeout == 600


def test_no_optimize_overrides_sunday_and_force(monkeypatch, capsys, tmp_path):
    mod = _load_cleanup()
    harness, rc = _run(
        mod,
        monkeypatch,
        tmp_path,
        ["--apply", "--optimize", "--no-optimize"],
        when=SUNDAY,
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert harness.opt == []
    assert "overrides" in out
    assert any(sql.startswith("DELETE") for sql in harness.main[0].cursor_obj.sql)


def test_low_fragment_skips_optimize(monkeypatch, capsys, tmp_path):
    mod = _load_cleanup()
    harness = _Harness(fragment=(10, 900, 100))
    harness, rc = _run(mod, monkeypatch, tmp_path, ["--apply"], harness=harness)
    out = capsys.readouterr().out
    assert rc == 0
    assert harness.opt == []
    assert "optimize-skipped" in out
    assert "0.0100 < 0.2" in out
    assert "failures: 0" in out


def test_zero_fragment_threshold_skips_lookup(monkeypatch, capsys, tmp_path):
    mod = _load_cleanup()
    forced, rc = _run(
        mod,
        monkeypatch,
        tmp_path,
        ["--apply", "--optimize", "--optimize-min-fragment", "0"],
        when=MONDAY,
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert len(forced.opt) == 2
    assert not any(
        "information_schema" in sql.lower() for sql in forced.main[0].cursor_obj.sql
    )
    assert "optimized" in out


def test_optimize_read_timeout_is_configurable(monkeypatch, tmp_path):
    mod = _load_cleanup()
    monkeypatch.setenv("CLEANUP_OPTIMIZE_READ_TIMEOUT", "42")
    from_env, rc = _run(
        mod,
        monkeypatch,
        tmp_path,
        ["--apply", "--optimize"],
        when=MONDAY,
    )
    assert rc == 0
    assert from_env.opt[0].read_timeout == 42
    assert from_env.opt[0].write_timeout == 42

    monkeypatch.setenv("CLEANUP_OPTIMIZE_READ_TIMEOUT", "42")
    from_cli, rc = _run(
        mod,
        monkeypatch,
        tmp_path,
        ["--apply", "--optimize", "--optimize-read-timeout", "90"],
        when=MONDAY,
    )
    assert rc == 0
    assert from_cli.opt[0].read_timeout == 90
    assert from_cli.opt[0].write_timeout == 90


def test_dead_cleanup_connection_is_rebuilt_before_next_table(monkeypatch, capsys, tmp_path):
    mod = _load_cleanup()
    harness = _Harness(fail_ping_after=1)
    harness, rc = _run(
        mod,
        monkeypatch,
        tmp_path,
        ["--apply", "--no-optimize"],
        when=MONDAY,
        harness=harness,
    )
    out = capsys.readouterr().out
    assert rc == 0
    assert "failures: 0" in out
    assert "[reconnect]" in out
    assert len(harness.main) == 2
    assert harness.opt == []
    first, second = harness.main
    assert first.closed is True
    assert first.pings == 2
    assert any("emo_mover_interpret" in sql and sql.startswith("DELETE") for sql in first.cursor_obj.sql)
    assert any("cron_logs" in sql and sql.startswith("DELETE") for sql in second.cursor_obj.sql)
    assert not any(sql.startswith("DELETE") and "cron_logs" in sql for sql in first.cursor_obj.sql)


def test_dry_run_keeps_would_delete_and_does_not_optimize(monkeypatch, capsys, tmp_path):
    mod = _load_cleanup()
    harness, rc = _run(mod, monkeypatch, tmp_path, [], when=SUNDAY)
    out = capsys.readouterr().out
    assert rc == 0
    assert "[would-delete]" in out
    assert "[delete]" not in out
    assert "rows_old (would-delete): 8" in out
    assert "dry-run" in out
    assert harness.opt == []
    assert not any(sql.startswith("DELETE") for sql in harness.main[0].cursor_obj.sql)


def test_invalid_optimize_options_exit_1(capsys):
    mod = _load_cleanup()
    assert mod.main(["--optimize-read-timeout", "0"]) == 1
    err = capsys.readouterr().err
    assert "optimize-read-timeout" in err
    assert mod.main(["--optimize-min-fragment", "-0.1"]) == 1
    assert "optimize-min-fragment" in capsys.readouterr().err
