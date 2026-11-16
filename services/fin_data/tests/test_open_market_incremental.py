"""A long provider history is backfilled once, then refreshed with a tail."""
from contextlib import closing
import importlib.util
from pathlib import Path

from core import open_market_products as store
from core.open_market_incremental import refresh_window
from core.db_connection import get_connection

spec = importlib.util.spec_from_file_location('incremental_source', Path(__file__).with_name('test_open_market_products.py'))
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)
source = fixture.source


def test_initial_backfill_is_not_shortened(source):
    assert refresh_window(store, 'stock_moneyflow', '000001.SZ', '2016-01-01', '2026-11-02') == ('2016-01-01', '2026-11-02')


def test_existing_history_refreshes_corrections_and_new_days(source):
    _, path = source
    store.save_snapshot('stock_moneyflow', '000001.SZ', '2016-01-01', '2026-11-01',
                        [{'trade_date': '20160105', 'ts_code': '000001.SZ', 'net_mf_amount': 1},
                         {'trade_date': '20261101', 'ts_code': '000001.SZ', 'net_mf_amount': 2}])
    assert refresh_window(store, 'stock_moneyflow', '000001.SZ', '2016-01-01', '2026-11-02') == ('2026-10-01', '2026-11-02')
    store.save_snapshot('stock_moneyflow', '000001.SZ', '2026-10-01', '2026-11-02',
                        [{'trade_date': '20261101', 'ts_code': '000001.SZ', 'net_mf_amount': 3},
                         {'trade_date': '20261102', 'ts_code': '000001.SZ', 'net_mf_amount': 4}])
    rows = store.snapshot('stock_moneyflow', '000001.SZ', '2016-01-01', '2026-11-02')
    assert {row['trade_date']: row['net_mf_amount'] for row in rows} == {'20160105': 1, '20261101': 3, '20261102': 4}
    with closing(get_connection(db_path=path)) as conn:
        assert conn.execute('SELECT COUNT(*) AS n FROM open_market_record').fetchone()['n'] == 4


def test_corrupt_or_empty_source_never_attests_existing_history(source):
    _, path = source
    identifier = store.save_snapshot('stock_moneyflow', '000001.SZ', '2016-01-01', '2026-11-01',
                                     [{'trade_date': '20160105', 'ts_code': '000001.SZ'}])
    with closing(get_connection(db_path=path)) as conn:
        conn.execute('UPDATE open_market_record SET payload_hash=NULL WHERE snapshot_id=%s', (identifier,))
        conn.commit()
    assert refresh_window(store, 'stock_moneyflow', '000001.SZ', '2016-01-01', '2026-11-02')[0] == '2016-01-01'
    store.save_snapshot('stock_margin', '000001.SZ', '2016-01-01', '2026-11-01', [])
    assert refresh_window(store, 'stock_margin', '000001.SZ', '2016-01-01', '2026-11-02')[0] == '2016-01-01'


def test_gap_and_unrelated_scope_never_skip_missing_history(source):
    store.save_snapshot('stock_moneyflow', '000001.SZ', '2020-01-01', '2026-11-01',
                        [{'trade_date': '20200102', 'ts_code': '000001.SZ'}])
    assert refresh_window(store, 'stock_moneyflow', '000001.SZ', '2016-01-01', '2026-11-02')[0] == '2016-01-01'
    assert refresh_window(store, 'stock_moneyflow', '000002.SZ', '2020-01-01', '2026-11-02')[0] == '2020-01-01'


def test_non_trade_date_datasets_keep_their_full_history_contract(source):
    store.save_snapshot('hk_income', '00700.HK', '2016-01-01', '2026-11-01',
                        [{'end_date': '20161231', 'ts_code': '00700.HK'}])
    assert refresh_window(store, 'hk_income', '00700.HK', '2016-01-01', '2026-11-02')[0] == '2016-01-01'


def test_damage_outside_collector_sample_does_not_shorten_backfill(source):
    _, path = source
    rows = [{'trade_date': '20160105', 'ts_code': '000001.SZ', 'index': index} for index in range(70)]
    identifier = store.save_snapshot('stock_moneyflow', '000001.SZ', '2016-01-01', '2026-11-01', rows)
    with closing(get_connection(db_path=path)) as conn:
        key = conn.execute('SELECT record_key FROM open_market_record WHERE snapshot_id=%s ORDER BY record_key DESC LIMIT 1',
                           (identifier,)).fetchone()['record_key']
        conn.execute('UPDATE open_market_record SET payload_hash=NULL WHERE snapshot_id=%s AND record_key=%s', (identifier, key))
        conn.commit()
    assert refresh_window(store, 'stock_moneyflow', '000001.SZ', '2016-01-01', '2026-11-02')[0] == '2016-01-01'
