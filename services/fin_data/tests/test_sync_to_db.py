"""sync_to_db 模块测试：用临时目录与临时 DB。"""
import json
import os
import shutil
import tempfile

import pytest

from core.db import init_db, list_by_date
from scripts.sync_to_db import load_daily_file, list_daily_files, sync_all


@pytest.fixture
def temp_data_dir():
    """临时 data/ths_flash 目录，内含一个日期 JSON。"""
    tmp = tempfile.mkdtemp()
    flash_dir = os.path.join(tmp, "ths_flash")
    os.makedirs(flash_dir)
    path = os.path.join(flash_dir, "2026-03-10.json")
    payload = {
        "date": "2026-03-10",
        "source": "10jqka_flash",
        "updated_at": "2026-03-10T12:00:00+08:00",
        "count": 1,
        "items": [
            {
                "id": 80001,
                "seq": 100,
                "title": "Sync测试",
                "summary": "摘要",
                "createTime": 1773144000,
                "updateTime": 1773144060,
                "url": "https://a.b/c",
                "appUrl": None,
                "shareUrl": None,
                "stocks": [],
                "fields": [],
                "tags": [],
                "type": 1,
                "picUrl": None,
                "source": None,
                "readAmount": 0,
                "shareAmount": 0,
            }
        ],
    }
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)
    yield flash_dir
    shutil.rmtree(tmp, ignore_errors=True)


@pytest.fixture
def temp_db_path():
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    yield path
    if os.path.exists(path):
        os.remove(path)


def test_load_daily_file_and_list_dates(temp_data_dir):
    """测试从临时目录读取单日 JSON（需 patch _data_dir）。"""
    import scripts.sync_to_db as mod
    original = mod._data_dir
    try:
        mod._data_dir = lambda: temp_data_dir
        dates = list_daily_files()
        assert "2026-03-10" in dates
        items = load_daily_file("2026-03-10")
        assert len(items) == 1
        assert items[0]["id"] == 80001
    finally:
        mod._data_dir = original


def test_sync_all(temp_data_dir, temp_db_path):
    """同步临时目录的 JSON 到临时 DB。"""
    import scripts.sync_to_db as mod
    original_data_dir = mod._data_dir
    try:
        mod._data_dir = lambda: temp_data_dir
        total, synced = sync_all(init=True, date_only="2026-03-10", db_path=temp_db_path)
        assert total == 1
        assert "2026-03-10" in synced
        items = list_by_date("2026-03-10", db_path=temp_db_path)
        assert len(items) == 1
        assert items[0]["title"] == "Sync测试"
    finally:
        mod._data_dir = original_data_dir
