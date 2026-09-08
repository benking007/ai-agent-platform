"""eastmoney_org_trade store 拆分后的 facade 与 CRUD 回归测试。"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from core import db
from stores import eastmoney_org_trade_store as store


ROOT = Path(__file__).resolve().parents[1]
FUNCTION_NAMES = (
    "upsert_eastmoney_org_trade_day",
    "list_eastmoney_org_trade_dates",
    "list_eastmoney_org_trade_by_date",
    "search_eastmoney_org_trade",
    "count_eastmoney_org_trade_by_date",
)

ORG_ITEMS = [
    {
        "SECUCODE": "002281.SZ",
        "SECURITY_CODE": "002281",
        "SECURITY_NAME_ABBR": "光迅科技",
        "CLOSE_PRICE": 86.16,
        "CHANGE_RATE": 9.9962,
        "BUY_AMT": 373643682.5,
        "SELL_AMT": 127970662.06,
        "NET_BUY_AMT": 245673020.44,
        "EXPLANATION": "日涨幅偏离值达到7%的前5只证券",
        "MARKET": "深市",
        "BUY_COUNT": 3,
        "SELL_COUNT": 1,
    },
    {
        "SECUCODE": "600519.SH",
        "SECURITY_CODE": "600519",
        "SECURITY_NAME_ABBR": "贵州茅台",
        "CLOSE_PRICE": 1800.0,
        "CHANGE_RATE": 1.23,
        "BUY_AMT": 100000000.0,
        "SELL_AMT": 50000000.0,
        "NET_BUY_AMT": 50000000.0,
        "EXPLANATION": "机构净买入较大",
        "MARKET": "沪市",
        "BUY_COUNT": 2,
        "SELL_COUNT": 1,
    },
]


def test_core_db_facade_reexports_store_function_objects() -> None:
    for name in FUNCTION_NAMES:
        assert getattr(db, name) is getattr(store, name)


@pytest.mark.parametrize(
    "imports",
    (
        """
import core.db as facade
import stores.eastmoney_org_trade_store as store
""",
        """
import stores.eastmoney_org_trade_store as store
assert "core.db" not in sys.modules
import core.db as facade
""",
    ),
    ids=("facade-first", "store-first"),
)
def test_import_orders_are_cycle_free(imports: str) -> None:
    names = repr(FUNCTION_NAMES)
    script = (
        "import sys\n"
        f"{imports}\n"
        f"for name in {names}:\n"
        "    assert getattr(facade, name) is getattr(store, name)\n"
    )

    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT,
        capture_output=True,
        text=True,
        timeout=10,
    )

    assert result.returncode == 0, result.stderr


def test_direct_store_sqlite_crud_and_day_replacement(temp_db) -> None:
    first_date = "2026-03-10"
    second_date = "2026-03-11"
    second_day_item = {
        **ORG_ITEMS[0],
        "SECUCODE": "300750.SZ",
        "SECURITY_CODE": "300750",
        "SECURITY_NAME_ABBR": "宁德时代",
        "EXPLANATION": "机构席位活跃",
    }

    assert store.upsert_eastmoney_org_trade_day(
        first_date, ORG_ITEMS, db_path=temp_db
    ) == 2
    assert store.upsert_eastmoney_org_trade_day(
        second_date, [second_day_item], db_path=temp_db
    ) == 1

    assert store.list_eastmoney_org_trade_dates(db_path=temp_db) == [
        second_date,
        first_date,
    ]
    assert store.count_eastmoney_org_trade_by_date(
        first_date, db_path=temp_db
    ) == 2

    rows = store.list_eastmoney_org_trade_by_date(first_date, db_path=temp_db)
    assert [row["symbol"] for row in rows] == ["002281.SZ", "600519.SH"]
    assert rows[0]["name"] == "光迅科技"
    assert rows[0]["net_buy_amt"] == ORG_ITEMS[0]["NET_BUY_AMT"]
    assert rows[0]["rank"] == 0
    assert rows[0]["raw"] == ORG_ITEMS[0]

    assert [
        row["security_code"]
        for row in store.search_eastmoney_org_trade(
            "净买入较大", limit=10, db_path=temp_db
        )
    ] == ["600519"]
    assert store.search_eastmoney_org_trade(
        "300750", limit=10, db_path=temp_db
    )[0]["name"] == "宁德时代"
    assert store.search_eastmoney_org_trade("  ", db_path=temp_db) == []

    replacement = {
        **ORG_ITEMS[0],
        "SECURITY_NAME_ABBR": "光迅科技更新",
        "NET_BUY_AMT": 300000000.0,
    }
    assert store.upsert_eastmoney_org_trade_day(
        first_date, [replacement], db_path=temp_db
    ) == 1

    replaced_rows = store.list_eastmoney_org_trade_by_date(
        first_date, db_path=temp_db
    )
    assert len(replaced_rows) == 1
    assert replaced_rows[0]["name"] == "光迅科技更新"
    assert replaced_rows[0]["net_buy_amt"] == 300000000.0
    assert store.search_eastmoney_org_trade(
        "贵州茅台", db_path=temp_db
    ) == []

    assert store.upsert_eastmoney_org_trade_day(
        first_date,
        [{"SECUCODE": "missing-required-fields"}],
        db_path=temp_db,
    ) == 0
    assert store.list_eastmoney_org_trade_by_date(
        first_date, db_path=temp_db
    ) == []
    assert store.count_eastmoney_org_trade_by_date(
        first_date, db_path=temp_db
    ) == 0
    assert store.list_eastmoney_org_trade_dates(db_path=temp_db) == [second_date]
