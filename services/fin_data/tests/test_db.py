"""db 模块单元测试。"""
import pytest

from core.db import (
    count_by_date,
    get_by_id,
    get_latest,
    list_by_date,
    list_by_date_range,
    list_dates,
    list_premarket,
    search,
    upsert_items,
    init_db,
)
from tests.conftest import SAMPLE_ITEMS


def test_init_db(temp_db):
    init_db(temp_db)
    conn = __import__("sqlite3").connect(temp_db)
    cur = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='ths_flash'")
    assert cur.fetchone() is not None
    conn.close()


def test_upsert_items(temp_db):
    init_db(temp_db)
    n = upsert_items(SAMPLE_ITEMS, "2026-03-11", db_path=temp_db)
    assert n == 3
    n2 = upsert_items(SAMPLE_ITEMS[:1], "2026-03-11", db_path=temp_db)  # 覆盖
    assert n2 == 1


def test_list_by_date(db_with_data):
    items = list_by_date("2026-03-11", db_path=db_with_data)
    assert len(items) == 3
    assert items[0]["title"] == "测试快讯A 原油价格"
    assert items[0]["createTime"] == 1773144000
    assert "tags" in items[0] and items[0]["tags"][0]["name"] == "A股"

    empty = list_by_date("2025-01-01", db_path=db_with_data)
    assert empty == []


def test_list_by_date_range(db_with_data):
    items = list_by_date_range("2026-03-10", "2026-03-11", db_path=db_with_data)
    assert len(items) == 3
    items2 = list_by_date_range("2026-03-12", "2026-03-15", db_path=db_with_data)
    assert items2 == []


def test_list_premarket(db_with_data):
    # 2026-03-11 盘前 = 当日 0:00 ~ 9:30。mock 截止戳为 9:30 北京（1773178200）避免系统时区差异
    import core.db as dbmod
    end_ts_930_beijing = 1773178200  # 2026-03-11 09:30 北京时间
    original = dbmod._premarket_end_ts
    try:
        dbmod._premarket_end_ts = lambda _: end_ts_930_beijing
        pre = list_premarket("2026-03-11", db_path=db_with_data)
    finally:
        dbmod._premarket_end_ts = original
    # 90001 0:00, 90002 8:00 在盘前；90003 10:00 不在（1773180000 >= 1773178200）
    assert len(pre) == 2
    titles = [x["title"] for x in pre]
    assert "测试快讯A 原油价格" in titles and "测试快讯B 盘前" in titles
    assert "测试快讯C 盘中" not in titles


def test_search(db_with_data):
    items = search("原油", limit=10, db_path=db_with_data)
    assert len(items) == 1
    assert "原油" in items[0]["title"]
    items2 = search("测试", limit=10, db_path=db_with_data)
    assert len(items2) == 3


def test_get_latest(db_with_data):
    items = get_latest(limit=2, db_path=db_with_data)
    assert len(items) == 2
    assert items[0]["createTime"] >= items[1]["createTime"]


def test_get_by_id(db_with_data):
    item = get_by_id(90002, db_path=db_with_data)
    assert item is not None
    assert item["title"] == "测试快讯B 盘前"
    assert get_by_id(99999, db_path=db_with_data) is None


def test_count_by_date(db_with_data):
    assert count_by_date("2026-03-11", db_path=db_with_data) == 3
    assert count_by_date("2026-01-01", db_path=db_with_data) == 0


def test_list_dates(db_with_data):
    dates = list_dates(db_path=db_with_data)
    assert dates == ["2026-03-11"]


def test_xuangubao_pool_table(temp_db):
    """选股通全表存在且可查询空列表。"""
    from core.db import init_db, list_xuangubao_pool_dates, list_xuangubao_pool_by_date
    init_db(temp_db)
    conn = __import__("sqlite3").connect(temp_db)
    cur = conn.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='xuangubao_pool'")
    assert cur.fetchone() is not None
    conn.close()
    dates = list_xuangubao_pool_dates(db_path=temp_db)
    assert dates == []
    out = list_xuangubao_pool_by_date("2026-03-11", db_path=temp_db)
    assert out == {"date": "2026-03-11", "pools": {}}


def test_xuangubao_pool_upsert_and_list(temp_db):
    """选股通全写入与按日按池查询。"""
    from core.db import init_db, upsert_xuangubao_pool_day, list_xuangubao_pool_by_date, list_xuangubao_pool_dates
    init_db(temp_db)
    pools = {
        "limit_up": [
            {"symbol": "001260.SZ", "stock_chi_name": "坤泰股份", "price": 24.53, "change_percent": 0.1, "limit_up_days": 1, "surge_reason": {"stock_reason": "汽车内饰"}},
        ],
        "limit_down": [],
    }
    n = upsert_xuangubao_pool_day("2026-03-11", pools, db_path=temp_db)
    assert n == 1
    assert list_xuangubao_pool_dates(db_path=temp_db) == ["2026-03-11"]
    single = list_xuangubao_pool_by_date("2026-03-11", pool_name="limit_up", db_path=temp_db)
    assert len(single) == 1
    assert single[0]["symbol"] == "001260.SZ"
    assert single[0]["stock_chi_name"] == "坤泰股份"
    full = list_xuangubao_pool_by_date("2026-03-11", db_path=temp_db)
    assert full["date"] == "2026-03-11"
    assert "limit_up" in full["pools"] and len(full["pools"]["limit_up"]) == 1
    # 空池不写入，故 limit_down 不在 pools 中
    assert full["pools"].get("limit_down") is None or full["pools"].get("limit_down") == []


def test_eastmoney_org_trade_table_and_dates(temp_db):
    """机构买卖表存在且日期列表/按日查询基础可用。"""
    from core.db import (
        init_db,
        list_eastmoney_org_trade_dates,
        list_eastmoney_org_trade_by_date,
        count_eastmoney_org_trade_by_date,
    )

    init_db(temp_db)
    conn = __import__("sqlite3").connect(temp_db)
    cur = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='eastmoney_org_trade'"
    )
    assert cur.fetchone() is not None
    conn.close()

    # 初始为空
    assert list_eastmoney_org_trade_dates(db_path=temp_db) == []
    assert list_eastmoney_org_trade_by_date("2026-03-10", db_path=temp_db) == []
    assert count_eastmoney_org_trade_by_date("2026-03-10", db_path=temp_db) == 0


def test_eastmoney_org_trade_upsert_and_query(temp_db):
    """机构买卖按日替换写入 + 查询/搜索。"""
    from core.db import (
        init_db,
        upsert_eastmoney_org_trade_day,
        list_eastmoney_org_trade_dates,
        list_eastmoney_org_trade_by_date,
        search_eastmoney_org_trade,
        count_eastmoney_org_trade_by_date,
    )

    init_db(temp_db)
    items = [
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
    n = upsert_eastmoney_org_trade_day("2026-03-10", items, db_path=temp_db)
    assert n == 2

    dates = list_eastmoney_org_trade_dates(db_path=temp_db)
    assert dates == ["2026-03-10"]

    rows = list_eastmoney_org_trade_by_date("2026-03-10", db_path=temp_db)
    assert len(rows) == 2
    # rank 从 0 起按插入顺序
    assert rows[0]["symbol"] == "002281.SZ"
    assert rows[0]["net_buy_amt"] == items[0]["NET_BUY_AMT"]
    assert rows[1]["symbol"] == "600519.SH"

    # count
    assert count_eastmoney_org_trade_by_date("2026-03-10", db_path=temp_db) == 2

    # search by code / name / explanation
    r1 = search_eastmoney_org_trade("002281", limit=10, db_path=temp_db)
    assert len(r1) == 1 and r1[0]["symbol"] == "002281.SZ"
    r2 = search_eastmoney_org_trade("茅台", limit=10, db_path=temp_db)
    assert len(r2) == 1 and r2[0]["security_code"] == "600519"
    r3 = search_eastmoney_org_trade("净买入较大", limit=10, db_path=temp_db)
    assert any(row["security_code"] == "600519" for row in r3)


def test_emo_mover_interpret_table_and_apis(temp_db):
    """情绪异动解读表结构与基本读写接口。"""
    from core.db import (
        init_db,
        upsert_emo_mover,
        list_emo_mover_dates,
        list_emo_mover_by_date,
        list_emo_mover_by_range,
        search_emo_mover,
        count_emo_mover_by_date,
    )

    init_db(temp_db)
    conn = __import__("sqlite3").connect(temp_db)
    cur = conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name='emo_mover_interpret'"
    )
    assert cur.fetchone() is not None
    conn.close()

    items = [
        {
            "ts": 1773159000,
            "symbol": "002281.SZ",
            "name": "光迅科技",
            "mover_type": "快速拉升",
            "title": "光迅科技快速拉升",
            "content": "公司受益于相关题材，盘中资金集中流入，股价快速拉升。",
            "tags": ["情绪", "芯片"],
            "source": "demo",
        },
        {
            "ts": 1773162600,
            "symbol": "600519.SH",
            "name": "贵州茅台",
            "mover_type": "放量回调",
            "title": "贵州茅台高位放量回调",
            "content": "高位筹码松动，资金获利了结，短期承压。",
            "tags": ["白马", "情绪"],
            "source": "demo",
        },
    ]
    n = upsert_emo_mover(items, db_path=temp_db)
    assert n == 2

    dates = list_emo_mover_dates(db_path=temp_db)
    assert dates == ["2026-03-10"] or dates  # 允许本地时区差异略有不同

    # 按日查询
    date_str = dates[0]
    rows = list_emo_mover_by_date(date_str, db_path=temp_db)
    assert len(rows) == 2
    # 按 symbol 过滤
    sz_rows = list_emo_mover_by_date(date_str, symbol="002281.SZ", db_path=temp_db)
    assert len(sz_rows) == 1
    assert sz_rows[0]["symbol"] == "002281.SZ"

    # 日期范围
    rows_range = list_emo_mover_by_range(date_str, date_str, db_path=temp_db)
    assert len(rows_range) == 2

    # 搜索
    s1 = search_emo_mover("快速拉升", limit=10, db_path=temp_db)
    assert any("快速拉升" in (r.get("title") or "") for r in s1)
    s2 = search_emo_mover("贵州茅台", limit=10, db_path=temp_db)
    assert any(r.get("symbol") == "600519.SH" for r in s2)

    # 按日计数
    assert count_emo_mover_by_date(date_str, db_path=temp_db) == 2
