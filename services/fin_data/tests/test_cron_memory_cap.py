"""cron 子进程地址空间上限：超限的任务记失败，父进程不被同一条限制带走。"""

from __future__ import annotations

import resource
import sys

import pytest

# 合成分配停在 256MiB。测试上限只有几十 MiB；上限没装上时子进程会自己停，
# 不会把这台机器的内存吃光。
_ALLOC_PAST_CAP = """
chunks = []
block = 4 * 1024 * 1024
used = 0
ceiling = 256 * 1024 * 1024
while used < ceiling:
    chunks.append(bytearray(block))
    used += block
print("allocated", used)
"""


def test_address_limit_defaults_to_one_gib_and_accepts_override(monkeypatch):
    from cron import cron_store

    monkeypatch.delenv(cron_store.CRON_CHILD_MEMORY_ENV, raising=False)
    assert cron_store.cron_child_address_limit_bytes() == 1024 ** 3
    assert cron_store.DEFAULT_CRON_CHILD_AS_BYTES == 1024 ** 3

    monkeypatch.setenv(cron_store.CRON_CHILD_MEMORY_ENV, "48M")
    assert cron_store.cron_child_address_limit_bytes() == 48 * 1024 ** 2

    monkeypatch.setenv(cron_store.CRON_CHILD_MEMORY_ENV, "1536M")
    assert cron_store.cron_child_address_limit_bytes() == 1536 * 1024 ** 2

    monkeypatch.setenv(cron_store.CRON_CHILD_MEMORY_ENV, "1073741824")
    assert cron_store.cron_child_address_limit_bytes() == 1024 ** 3

    monkeypatch.setenv(cron_store.CRON_CHILD_MEMORY_ENV, "not-a-size")
    assert cron_store.cron_child_address_limit_bytes() == 1024 ** 3


def test_child_under_cap_still_succeeds(tmp_path, monkeypatch):
    from cron import cron_store

    monkeypatch.setenv(cron_store.CRON_CHILD_MEMORY_ENV, "64M")
    monkeypatch.setitem(
        cron_store.SOURCE_COMMANDS,
        "cron_memory_cap_probe",
        [
            sys.executable,
            "-c",
            "import resource; print(resource.getrlimit(resource.RLIMIT_AS)[0])",
        ],
    )
    parent_before = resource.getrlimit(resource.RLIMIT_AS)
    db = str(tmp_path / "cron.db")
    task = cron_store.create_task(
        "cron_memory_cap_probe", "0 0 * * *", label="mem-ok", db_path=db
    )

    log_id = cron_store.run_task_impl(task["id"], db_path=db)
    log = cron_store.get_log(log_id, db_path=db)

    assert log["status"] == "success"
    assert log["finished_at"]
    assert "67108864" in log["output"]
    assert resource.getrlimit(resource.RLIMIT_AS) == parent_before


def test_child_over_cap_is_failed_and_parent_stays_up(tmp_path, monkeypatch):
    from cron import cron_store

    monkeypatch.setenv(cron_store.CRON_CHILD_MEMORY_ENV, "48M")
    monkeypatch.setitem(
        cron_store.SOURCE_COMMANDS,
        "cron_memory_cap_probe",
        [sys.executable, "-c", _ALLOC_PAST_CAP],
    )
    parent_before = resource.getrlimit(resource.RLIMIT_AS)
    db = str(tmp_path / "cron.db")
    task = cron_store.create_task(
        "cron_memory_cap_probe", "0 0 * * *", label="mem-over", db_path=db
    )

    log_id = cron_store.run_task_impl(task["id"], db_path=db)
    log = cron_store.get_log(log_id, db_path=db)

    assert log["status"] == "failed"
    assert log["finished_at"]
    assert log["error_msg"].startswith("内存上限:")
    assert "50331648" in log["error_msg"]
    assert "FIN_DATA_CRON_MEMORY_MAX" in log["error_msg"]
    assert "MemoryError" in (log["error_msg"] + log["output"] + (log["stderr_output"] or ""))
    assert "allocated" not in (log["output"] or "")
    assert resource.getrlimit(resource.RLIMIT_AS) == parent_before
    # 父进程没有继承 48MiB 上限，仍然能分配。
    blob = bytearray(8 * 1024 * 1024)
    assert len(blob) == 8 * 1024 * 1024


def test_address_limit_parser_rejects_sub_kib_values(monkeypatch):
    from cron import cron_store

    with pytest.raises(ValueError):
        cron_store._parse_address_limit("0")
    with pytest.raises(ValueError):
        cron_store._parse_address_limit("512")
    monkeypatch.setenv(cron_store.CRON_CHILD_MEMORY_ENV, "0")
    assert cron_store.cron_child_address_limit_bytes() == cron_store.DEFAULT_CRON_CHILD_AS_BYTES
