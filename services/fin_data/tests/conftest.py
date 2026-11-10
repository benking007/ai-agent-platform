"""pytest  fixtures：内存 SQLite 与测试数据。"""
import json
import os
import tempfile

import pytest

# 确保能导入项目根模块
import sys
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.db import init_db, upsert_items


@pytest.fixture(autouse=True)
def _isolated_tushare_limiter_state(tmp_path, monkeypatch):
    if not os.environ.get("FIN_DATA_TUSHARE_LIMITER_STATE"):
        monkeypatch.setenv("FIN_DATA_TUSHARE_LIMITER_STATE", str(tmp_path / "tushare-rate.json"))

# 测试用样本（与同花顺 API 结构一致）
SAMPLE_ITEMS = [
    {
        "id": 90001,
        "seq": 1001,
        "title": "测试快讯A 原油价格",
        "summary": "原油价格今日上涨",
        "createTime": 1773144000,   # 2026-03-11 00:00:00+08
        "updateTime": 1773144060,
        "url": "https://example.com/1",
        "appUrl": None,
        "shareUrl": None,
        "stocks": [],
        "fields": [],
        "tags": [{"id": 21103, "name": "A股"}],
        "type": 1,
        "picUrl": None,
        "source": None,
        "readAmount": 100,
        "shareAmount": 10,
    },
    {
        "id": 90002,
        "seq": 1002,
        "title": "测试快讯B 盘前",
        "summary": "盘前市场动态",
        "createTime": 1773158400,   # 2026-03-11 08:00:00+08，早于 9:30
        "updateTime": 1773158460,
        "url": "https://example.com/2",
        "appUrl": None,
        "shareUrl": None,
        "stocks": [],
        "fields": [],
        "tags": [],
        "type": 1,
        "picUrl": None,
        "source": None,
        "readAmount": 200,
        "shareAmount": 20,
    },
    {
        "id": 90003,
        "seq": 1003,
        "title": "测试快讯C 盘中",
        "summary": "午后股市",
        "createTime": 1773180000,   # 2026-03-11 10:00:00+08，晚于 9:30
        "updateTime": 1773180060,
        "url": "https://example.com/3",
        "appUrl": None,
        "shareUrl": None,
        "stocks": [],
        "fields": [],
        "tags": [{"id": 21107, "name": "美股"}],
        "type": 1,
        "picUrl": None,
        "source": None,
        "readAmount": 300,
        "shareAmount": 30,
    },
]


@pytest.fixture
def temp_db():
    """临时数据库路径，测试结束后删除。"""
    fd, path = tempfile.mkstemp(suffix=".db")
    os.close(fd)
    try:
        yield path
    finally:
        if os.path.exists(path):
            os.remove(path)


@pytest.fixture
def db_with_data(temp_db):
    """已建表并写入 SAMPLE_ITEMS 的数据库（日期 2026-03-11）。"""
    init_db(temp_db)
    upsert_items(SAMPLE_ITEMS, "2026-03-11", db_path=temp_db)
    return temp_db
