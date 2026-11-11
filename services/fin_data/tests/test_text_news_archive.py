"""Rolling news generations hand the part they no longer cover to a durable archive."""
from contextlib import closing

import pytest

from core.db_connection import get_connection
from open_products import text_native as text


def _item(stamp, ident, title='快讯'):
    return {'newsId': f'ths:{ident}', 'date': stamp, 'title': title, 'summary': ''}


@pytest.fixture
def conn(tmp_path):
    with closing(get_connection(db_path=str(tmp_path / 'news.db'))) as c:
        text.migrate(c)
        yield c


def _publish(conn, rows, start, end):
    text.publish_news(conn, rows, start, end, observed_at=1.0, publication_deadline=10.0**10)


def _ids(body):
    return [row['newsId'] for row in body['items']]


def test_rolled_off_news_stays_queryable(conn):
    _publish(conn, [_item('2026-11-05 07:00:00', 1), _item('2026-11-05 11:00:00', 2)], '2026-11-05 06:00:00', '2026-11-05 12:00:00')
    _publish(conn, [_item('2026-11-05 11:00:00', 2, '更正'), _item('2026-11-05 13:00:00', 3)], '2026-11-05 08:00:00', '2026-11-05 14:00:00')
    assert conn.execute('SELECT COUNT(*) AS n FROM open_text_news_batch').fetchone()['n'] == 1

    assert _ids(text.news(conn, start=None, end=None, title=None, page=1, page_size=100)) == ['ths:3', 'ths:2']
    body = text.news(conn, start='2026-11-05 06:00:00', end='2026-11-05 14:00:00', title=None, page=1, page_size=100)
    assert _ids(body) == ['ths:3', 'ths:2', 'ths:1']
    assert body['items'][1]['title'] == '更正' and body['coverage']['historical_archive'] is True
    assert _ids(text.news(conn, start='2026-11-05 06:00:00', end='2026-11-05 07:30:00', title=None, page=1, page_size=100)) == ['ths:1']


def test_archive_spans_days_and_extends_one_chunk_per_day(conn):
    _publish(conn, [_item('2026-11-05 22:00:00', 1), _item('2026-11-06 01:00:00', 2)], '2026-11-05 21:00:00', '2026-11-06 03:00:00')
    _publish(conn, [_item('2026-11-06 03:30:00', 3)], '2026-11-06 02:00:00', '2026-11-06 04:00:00')
    _publish(conn, [_item('2026-11-06 03:30:00', 3), _item('2026-11-06 04:30:00', 4)], '2026-11-06 03:00:00', '2026-11-06 05:00:00')
    chunks = [dict(r) for r in conn.execute('SELECT day,window_start,window_end,row_count FROM open_text_news_archive ORDER BY window_start').fetchall()]
    assert chunks == [
        {'day': '2026-11-05', 'window_start': '2026-11-05 21:00:00', 'window_end': '2026-11-05 23:59:59', 'row_count': 1},
        {'day': '2026-11-06', 'window_start': '2026-11-06 00:00:00', 'window_end': '2026-11-06 02:59:59', 'row_count': 1},
    ]
    body = text.news(conn, start='2026-11-05 21:00:00', end='2026-11-06 05:00:00', title=None, page=1, page_size=100)
    assert _ids(body) == ['ths:4', 'ths:3', 'ths:2', 'ths:1']


def test_collection_outage_leaves_a_hole_that_is_not_papered_over(conn):
    _publish(conn, [_item('2026-11-05 07:00:00', 1)], '2026-11-05 06:00:00', '2026-11-05 12:00:00')
    _publish(conn, [_item('2026-11-05 20:00:00', 2)], '2026-11-05 18:00:00', '2026-11-06 00:00:00')
    with pytest.raises(LookupError):
        text.news(conn, start='2026-11-05 06:00:00', end='2026-11-05 20:00:00', title=None, page=1, page_size=100)
    assert _ids(text.news(conn, start='2026-11-05 06:00:00', end='2026-11-05 12:00:00', title=None, page=1, page_size=100)) == ['ths:1']
    with pytest.raises(LookupError):
        text.news(conn, start='2026-11-05 05:00:00', end='2026-11-05 12:00:00', title=None, page=1, page_size=100)


def test_corrupt_archive_chunk_is_refused(conn):
    _publish(conn, [_item('2026-11-05 07:00:00', 1)], '2026-11-05 06:00:00', '2026-11-05 12:00:00')
    _publish(conn, [_item('2026-11-05 13:00:00', 2)], '2026-11-05 08:00:00', '2026-11-05 14:00:00')
    conn.execute("UPDATE open_text_news_archive SET checksum='0'")
    conn.commit()
    with pytest.raises(LookupError):
        text.news(conn, start='2026-11-05 06:00:00', end='2026-11-05 14:00:00', title=None, page=1, page_size=100)
