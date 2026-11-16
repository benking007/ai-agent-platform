"""Retained correction tails page across years without unbounded payload reads."""
from contextlib import closing
from datetime import date, timedelta
import importlib.util
from pathlib import Path

import pytest

from core import open_market_products as store
from core import open_market_history as history
from core.db_connection import get_connection


spec = importlib.util.spec_from_file_location('paged_history_source', Path(__file__).with_name('test_open_market_products.py'))
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)
source = fixture.source

DATASET, SUBJECT = 'stock_moneyflow', '000001.SZ'


def save(start, end, rows, captured):
    return store.save_snapshot(DATASET, SUBJECT, start, end, rows, captured_at=captured)


def row(day, value):
    return {'ts_code': SUBJECT, 'trade_date': day.strftime('%Y%m%d'), 'net_mf_amount': value}


def test_more_than_four_hundred_rolling_tails_preserve_long_history(source):
    base = date(2024, 1, 1)
    save('2023-01-01', base.isoformat(), [row(date(2023, 1, 2), -1), row(base, 0)], '2024-01-01T12:00:00+00:00')
    for index in range(1, 406):
        end = base + timedelta(days=index)
        start = end - timedelta(days=31)
        save(start.isoformat(), end.isoformat(), [row(start + timedelta(days=offset), index) for offset in range(32)],
             end.isoformat() + 'T12:00:00+00:00')
    found = store.snapshot(DATASET, SUBJECT, '2023-01-01', end.isoformat())
    actual = {item['trade_date']: item['net_mf_amount'] for item in found}
    assert len(actual) == len(found)
    assert actual['20230102'] == -1 and actual['20240101'] == 31
    assert actual[end.strftime('%Y%m%d')] == 405


def test_keyset_pages_use_timestamp_and_id_for_identical_capture_times(source):
    _, path = source
    start = date(2025, 1, 1)
    identities = [save((start + timedelta(days=index)).isoformat(), (start + timedelta(days=index)).isoformat(),
                       [row(start + timedelta(days=index), index)], '2025-02-01T12:00:00+00:00') for index in range(9)]
    with closing(get_connection(db_path=path)) as conn:
        headers = list(history._headers(store, conn.cursor(), DATASET, SUBJECT, start.isoformat(), '2025-01-09', 2))
    assert [header['snapshot_id'] for header in headers] == sorted(identities, reverse=True)
    assert len(store.snapshot(DATASET, SUBJECT, start.isoformat(), '2025-01-09')) == 9


def test_covered_old_bodies_are_not_loaded_or_rejected(source, monkeypatch):
    _, path = source
    old = save('2025-01-01', '2025-01-02', [row(date(2025, 1, 1), 1)], '2025-01-03T00:00:00+00:00')
    newest = save('2025-01-01', '2025-01-02', [row(date(2025, 1, 1), 2)], '2025-01-04T00:00:00+00:00')
    with closing(get_connection(db_path=path)) as conn:
        conn.execute('UPDATE open_market_record SET payload_hash=NULL WHERE snapshot_id=%s', (old,));conn.commit()
        original = store._snapshot_rows
        loaded = []
        def read(cur, dataset, subject, header):
            loaded.append(header['snapshot_id'])
            return original(cur, dataset, subject, header)
        monkeypatch.setattr(store, '_snapshot_rows', read)
        assert store._assembled_history(conn.cursor(), DATASET, SUBJECT, '2025-01-01', '2025-01-02', 'trade_date')[0]['net_mf_amount'] == 2
    assert loaded == [newest]


def test_payload_budget_is_checked_before_loading_longtext(source, monkeypatch):
    _, path = source
    save('2025-01-01', '2025-01-01', [row(date(2025, 1, 1), 1)], '2025-01-02T00:00:00+00:00')
    monkeypatch.setattr(history, 'MAX_DECODED_BYTES', 10)
    def unexpected(*args):
        raise AssertionError('payload body was fetched after its byte budget was exceeded')
    monkeypatch.setattr(store, '_snapshot_rows', unexpected)
    with closing(get_connection(db_path=path)) as conn, pytest.raises(store.ProductUnavailable, match='bounded size'):
        store._assembled_history(conn.cursor(), DATASET, SUBJECT, '2025-01-01', '2025-01-01', 'trade_date')


def test_empty_header_scan_has_an_independent_bound(source, monkeypatch):
    for end in ('2025-01-02', '2025-01-03', '2025-01-04'):
        save('2025-01-01', end, [], '2025-01-05T00:00:00+00:00')
    monkeypatch.setattr(history, 'MAX_SCANNED_HEADERS', 2)
    monkeypatch.setattr(store, 'MAX_ASSEMBLED_SNAPSHOTS', 1)
    with pytest.raises(store.ProductUnavailable, match='bounded scan'):
        store.snapshot(DATASET, SUBJECT, '2025-01-01', '2025-01-04')


def test_output_row_budget_remains_enforced(source, monkeypatch):
    for day in (date(2025, 1, 1), date(2025, 1, 2)):
        save(day.isoformat(), day.isoformat(), [row(day, 1)], '2025-01-03T00:00:00+00:00')
    monkeypatch.setattr(store, 'MAX_ASSEMBLED_ROWS', 1)
    with pytest.raises(store.ProductUnavailable, match='bounded size'):
        store.snapshot(DATASET, SUBJECT, '2025-01-01', '2025-01-02')


def test_corrupt_contributing_history_still_fails_closed(source):
    _, path = source
    oldest = save('2025-01-01', '2025-01-01', [row(date(2025, 1, 1), 1)], '2025-01-03T00:00:00+00:00')
    save('2025-01-02', '2025-01-02', [row(date(2025, 1, 2), 2)], '2025-01-04T00:00:00+00:00')
    with closing(get_connection(db_path=path)) as conn:
        conn.execute('UPDATE open_market_record SET payload_hash=NULL WHERE snapshot_id=%s', (oldest,));conn.commit()
    with pytest.raises(store.ProductUnavailable, match='integrity'):
        store.snapshot(DATASET, SUBJECT, '2025-01-01', '2025-01-02')
