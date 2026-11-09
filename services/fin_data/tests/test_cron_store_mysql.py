"""cron_tasks / cron_logs 迁移与 seed 语义在隔离 MySQL 库上的验证（需显式提供 COMPAT_TEST_MYSQL_*）。"""
from __future__ import annotations

import os

import pytest

LEGACY_MYSQL_SCHEMA = (
    """CREATE TABLE cron_tasks (
        id INT AUTO_INCREMENT PRIMARY KEY,
        source_id VARCHAR(512) NOT NULL,
        label VARCHAR(512),
        cron_expr VARCHAR(512) NOT NULL,
        enabled INT NOT NULL DEFAULT 1,
        created_at VARCHAR(512) NOT NULL,
        updated_at VARCHAR(512) NOT NULL
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
    """CREATE TABLE cron_logs (
        id INT AUTO_INCREMENT PRIMARY KEY,
        task_id INT NOT NULL,
        started_at VARCHAR(512) NOT NULL,
        finished_at VARCHAR(512),
        `status` VARCHAR(512) NOT NULL,
        output LONGTEXT,
        error_msg VARCHAR(512),
        FOREIGN KEY (task_id) REFERENCES cron_tasks(id)
    ) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4""",
)


@pytest.fixture
def mysql_cron(monkeypatch):
    host = os.getenv("COMPAT_TEST_MYSQL_HOST")
    if not host:
        pytest.skip("Set COMPAT_TEST_MYSQL_HOST for isolated database checks")
    database = os.getenv("COMPAT_TEST_MYSQL_DATABASE", "fin_data_open_test")
    if not database.endswith("_test"):
        pytest.fail("cron MySQL tests require an isolated database ending in _test")
    import pymysql

    import core.db_connection as db_connection
    from cron import cron_store

    class _Pool:
        def return_connection(self, raw, _profile):
            try:
                raw.rollback()
            finally:
                raw.close()

    def connect(db_path=None, **_kwargs):
        assert db_path is None
        raw = pymysql.connect(
            host=host,
            port=int(os.getenv("COMPAT_TEST_MYSQL_PORT", "3306")),
            user=os.environ["COMPAT_TEST_MYSQL_USER"],
            password=os.environ["COMPAT_TEST_MYSQL_PASSWORD"],
            database=database,
            charset="utf8mb4",
            cursorclass=pymysql.cursors.DictCursor,
            autocommit=False,
            connect_timeout=3,
        )
        return db_connection._MySQLConnectionWrapper(raw, _Pool(), (3, 30, 30))

    def query(sql, args=()):
        conn = connect()
        try:
            return conn.execute(sql, args).fetchall()
        finally:
            conn.close()

    def reset(legacy: bool) -> None:
        conn = connect()
        try:
            conn.execute("DROP TABLE IF EXISTS cron_logs")
            conn.execute("DROP TABLE IF EXISTS cron_tasks")
            if legacy:
                for ddl in LEGACY_MYSQL_SCHEMA:
                    conn.execute(ddl)
            conn.commit()
        finally:
            conn.close()
        db_connection._SCHEMA_EXECUTED.clear()
        cron_store._MIGRATED.clear()

    monkeypatch.setattr(db_connection, "is_mysql", lambda: True)
    monkeypatch.setattr(cron_store, "get_connection", connect)
    monkeypatch.setattr(db_connection, "_SCHEMA_EXECUTED", set())
    monkeypatch.setattr(cron_store, "_MIGRATED", set())
    yield query, reset
    reset(False)


def _fk_rules(query) -> list[tuple[str, str]]:
    rows = query(
        "SELECT constraint_name AS fk, delete_rule AS on_delete "
        "FROM information_schema.referential_constraints "
        "WHERE constraint_schema = DATABASE() AND table_name = 'cron_logs'"
    )
    return sorted((r["fk"], r["on_delete"]) for r in rows)


def _task(query, source_id: str) -> dict:
    rows = query("SELECT * FROM cron_tasks WHERE source_id = ? ORDER BY id", (source_id,))
    assert len(rows) == 1, rows
    return dict(rows[0])


def test_fresh_mysql_schema_cascades_and_seed_only_inserts(mysql_cron, monkeypatch):
    from cron import cron_store

    query, reset = mysql_cron
    reset(False)
    cron_store.init_cron_tables()
    assert query("SELECT COUNT(*) AS n FROM cron_tasks")[0]["n"] == 0
    assert [rule for _, rule in _fk_rules(query)] == ["CASCADE"]

    assert cron_store.seed_builtin_cron_tasks()["inserted"] == len(cron_store.BUILTIN_CRON_TASKS)
    ths = _task(query, "ths_flash")
    cron_store.update_task(ths["id"], enabled=False, cron_expr="0 9 * * 0-4")
    log_id = cron_store.add_log(ths["id"])
    cron_store.update_log(log_id, "success", output="ok", stderr_output="")

    spec = dict(cron_store.BUILTIN_CRON_TASKS["ths_flash"], cron_expr="5,35 * * * *")
    monkeypatch.setitem(cron_store.BUILTIN_CRON_TASKS, "ths_flash", spec)
    stats = cron_store.seed_builtin_cron_tasks()
    assert (stats["inserted"], stats["upgraded"], stats["kept_operator_edit"]) == (0, 0, 1)
    ths = _task(query, "ths_flash")
    assert (ths["enabled"], ths["cron_expr"]) == (0, "0 9 * * 0-4")

    assert cron_store.delete_task(ths["id"]) is True
    assert cron_store.get_log(log_id) is None


def test_legacy_mysql_tables_are_migrated_and_rows_kept(mysql_cron, monkeypatch):
    from cron import cron_store

    query, reset = mysql_cron
    reset(True)
    assert [rule for _, rule in _fk_rules(query)] in (["NO ACTION"], ["RESTRICT"])
    yp = cron_store.BUILTIN_CRON_TASKS["yp_topic"]
    conn = cron_store.get_connection()
    try:
        conn.execute(
            "INSERT INTO cron_tasks (source_id, label, cron_expr, enabled, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, 'legacy', 'legacy')",
            ("ths_flash", "同花快讯", "0 9 * * 0-4", 0),
        )
        conn.execute(
            "INSERT INTO cron_tasks (source_id, label, cron_expr, enabled, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, 'legacy', 'legacy')",
            ("yp_topic", yp["label"], yp["cron_expr"], 0),
        )
        conn.execute(
            "INSERT INTO cron_logs (task_id, started_at, status) VALUES (1, 't', 'success')"
        )
        conn.commit()
    finally:
        conn.close()

    stats = cron_store.seed_builtin_cron_tasks()
    assert stats["adopted"] == 2
    fks = _fk_rules(query)
    assert fks == [("fk_cron_logs_task_id", "CASCADE")]
    cols = {r["col"] for r in query(
        "SELECT column_name AS col FROM information_schema.columns "
        "WHERE table_schema = DATABASE() AND table_name = 'cron_logs'"
    )}
    assert "stderr_output" in cols
    ths = _task(query, "ths_flash")
    assert (ths["enabled"], ths["cron_expr"], ths["updated_at"], ths["builtin_key"]) == (
        0, "0 9 * * 0-4", "legacy", "ths_flash",
    )

    monkeypatch.setitem(
        cron_store.BUILTIN_CRON_TASKS, "yp_topic", dict(yp, cron_expr="20 15,18 * * 0-4")
    )
    cron_store._MIGRATED.clear()
    stats = cron_store.seed_builtin_cron_tasks()
    assert (stats["upgraded"], stats["adopted"]) == (1, 0)
    row = _task(query, "yp_topic")
    assert (row["cron_expr"], row["enabled"]) == ("20 15,18 * * 0-4", 0)
    assert _fk_rules(query) == fks

    conn = cron_store.get_connection()
    try:
        conn.execute("DELETE FROM cron_tasks WHERE id = ?", (ths["id"],))
        conn.commit()
    finally:
        conn.close()
    assert query("SELECT COUNT(*) AS n FROM cron_logs")[0]["n"] == 0
