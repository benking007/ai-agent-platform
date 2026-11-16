"""Realtime publishers archive the generation they replace instead of deleting it."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import importlib.util
from pathlib import Path
import json

import pytest

from core.db_connection import get_connection
from core import open_platform_bootstrap as base
from open_products import etf_realtime, realtime_archive, stock_flow_market as market, tail_issue_store

ZONE = timezone(timedelta(hours=8))


def _sqlite(tmp_path, name):
    path = str(tmp_path / name)
    with closing(get_connection(db_path=path)) as conn:
        base.migrate(conn, mysql=False)
        tail_issue_store.migrate(conn)
    return lambda: get_connection(db_path=path)


def test_etf_generations_are_archived_whole(tmp_path):
    factory = _sqlite(tmp_path, 'etf.db')
    stamp = datetime(2026, 11, 6, 10, 25, tzinfo=ZONE).timestamp()
    raw = {'ts_code': '159919.SZ', 'trade_time': '2026-11-06 10:24:55', 'price': 4.123, 'iopv': 4.456, 'pre_iopv': 4.4, 'vol': 100,
           'num': 2, 'amount': 412.3, 'buy_num': 0, 'buy_vol': 0, 'sell_num': 0, 'sell_vol': 0}
    with closing(factory()) as conn:
        etf_realtime.migrate(conn)
        for code in ('159919', '159920'):
            conn.execute("INSERT INTO core_instruments(symbol,code,name,market,asset_type,instrument_type,currency,is_index,governance_flag) "
                         "VALUES(%s,%s,%s,'SZ','ETF','fund','CNY',0,'active')", (code + '.SZ', code, '基金' + code))
        conn.commit()
        etf_realtime.publish(conn, [raw, {**raw, 'ts_code': '159920.SZ'}], now=stamp)
        first = conn.execute('SELECT batch_id FROM open_etf_realtime_batch').fetchone()['batch_id']
        etf_realtime.publish(conn, [{**raw, 'price': 4.2}, {**raw, 'ts_code': '159920.SZ'}], now=stamp + 30)

        archived = realtime_archive.read(conn, etf_realtime.ARCHIVE_FEED, 0, stamp + 60)
        assert [g['generation_id'] for g in archived] == [first]
        assert sorted((r['ts_code'], r['price']) for r in archived[0]['rows']) == [('159919.SZ', 4.123), ('159920.SZ', 4.123)]
        assert archived[0]['session_date'] == '2026-11-06'
        assert conn.execute('SELECT COUNT(*) AS n FROM rt_etf_iopv_snapshot').fetchone()['n'] == 2


def test_whole_market_flow_generations_are_archived_whole(tmp_path, monkeypatch):
    factory = _sqlite(tmp_path, 'flow.db')
    raw = json.loads((Path(__file__).parent / 'fixtures/stock_signals_public/flow.json').read_text())['data']['diff'][0]
    monkeypatch.setattr(market.time, 'time', lambda: raw['f124'] + 1)
    with closing(factory()) as conn:
        market.migrate(conn)
        codes = [str(600000 + i) for i in range(3)]
        conn.executemany("INSERT INTO core_instruments(code,symbol,market,name,instrument_type,asset_type,is_index,governance_flag,currency) "
                         "VALUES(%s,%s,'SH',%s,'equity','EQUITY',0,'active','CNY')", [(c, c + '.SH', '测试' + c) for c in codes])
        conn.commit()
        fetch = lambda url, client: {'rc': 0, 'data': {'total': 3, 'diff': [{**raw, 'f12': c, 'f13': 1} for c in codes]}}
        market.collect(conn, None, fetch=fetch)
        first = conn.execute('SELECT generation_id FROM open_stock_flow_generation').fetchone()['generation_id']
        market.collect(conn, None, fetch=fetch)

        archived = realtime_archive.read(conn, market.ARCHIVE_FEED, 0, raw['f124'] + 10)
        assert [g['generation_id'] for g in archived] == [first]
        assert sorted(r['stockCode'] for r in archived[0]['rows']) == codes
        assert archived[0]['header']['row_count'] == 3


_spec = importlib.util.spec_from_file_location('rt_archive_fixture', Path(__file__).with_name('test_open_market_products.py'))
_fixture = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_fixture)


@pytest.fixture
def market_source(tmp_path, monkeypatch):
    fixture = _fixture.source.__wrapped__(tmp_path, monkeypatch)
    client, path = next(fixture)
    with closing(get_connection(db_path=path)) as conn:
        conn.execute("ALTER TABLE core_instruments ADD COLUMN list_status TEXT DEFAULT 'L'")
        conn.commit()
    yield path
    try:
        next(fixture)
    except StopIteration:
        pass


def test_market_realtime_keeps_one_latest_state_per_session(market_source):
    from core import open_market_realtime as rt
    now = datetime.now(ZONE)
    clock = lambda: (now, now.date().isoformat(), True)
    quote = lambda close: [dict(ts_code='000001.SZ', trade_time=now.isoformat(), pre_close=10, close=close, open=10, high=12, low=9, vol=200, amount=2000)]
    rt.collect_feed('a', call=lambda *a, **k: quote(11), clock=clock())
    old = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    with closing(get_connection(db_path=market_source)) as conn:
        conn.execute("UPDATE open_market_snapshot SET captured_at=%s WHERE dataset IN (%s,%s)", (old, 'rt_stock', rt.FEED_DATASETS['rt_stock']))
        conn.commit()
    rt.collect_feed('a', call=lambda *a, **k: quote(12), clock=clock())

    with closing(get_connection(db_path=market_source)) as conn:
        # This current-state publisher does not create an unbounded intraday
        # archive; historical trading sessions have their own stable slots.
        assert conn.execute("SELECT name FROM sqlite_master WHERE name='open_realtime_archive'").fetchone() is None
        assert conn.execute('SELECT COUNT(*) AS n FROM open_market_snapshot').fetchone()['n'] == 2
        assert conn.execute('SELECT COUNT(*) AS n FROM open_market_record').fetchone()['n'] == 2
        left = conn.execute("SELECT COUNT(*) AS n FROM open_market_snapshot WHERE captured_at=%s", (old,)).fetchone()['n']
        assert left == 0
    assert rt.latest_quotes('rt_stock', ['000001.SZ'])['000001.SZ']['close'] == 12


def test_corrupt_archive_generation_is_refused(tmp_path):
    with closing(get_connection(db_path=str(tmp_path / 'a.db'))) as conn:
        realtime_archive.ensure(conn)
        realtime_archive.archive(conn, 'feed', 'g1', 100.0, [{'x': 1}])
        conn.execute("UPDATE open_realtime_archive SET payload_hash='0'")
        conn.commit()
        with pytest.raises(LookupError):
            realtime_archive.read(conn, 'feed', 0, 200)
