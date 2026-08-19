"""dual_write：SQLite / db_path 下必须跳过，且失败不影响老表。"""
from core.dual_write import is_enabled, maybe, unix_to_dt, trunc, as_json


def test_is_enabled_off_when_db_path():
    assert is_enabled(db_path="/tmp/x.db") is False


def test_maybe_skip_on_sqlite_db_path():
    called = []

    def boom():
        called.append(1)
        raise RuntimeError("should not run")

    assert maybe("news_flash", boom, db_path="/tmp/x.db") == 0
    assert called == []


def test_maybe_swallows_exception_when_forced(monkeypatch):
    import core.dual_write as dw

    monkeypatch.setattr(dw, "is_enabled", lambda db_path=None: True)

    def boom():
        raise RuntimeError("new table down")

    assert maybe("news_flash", boom) == 0


def test_unix_to_dt_and_trunc():
    assert unix_to_dt(None) is None
    assert unix_to_dt(0) is None
    assert unix_to_dt("2026-08-19 12:00:00") == "2026-08-19 12:00:00"
    assert trunc("abcdef", 3) == "abc"
    assert as_json({"a": 1}) == '{"a": 1}'
    assert as_json(None) is None
