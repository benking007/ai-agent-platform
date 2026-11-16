"""Compaction CLI persists a cursor only after bounded committed work."""
import argparse
from contextlib import closing
import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys

import pytest
from core import open_market_products as store
from core.db_connection import get_connection
from scripts.open_market_prune import add_arguments, run

spec = importlib.util.spec_from_file_location('prune_cli_source', Path(__file__).with_name('test_open_market_products.py'))
fixture = importlib.util.module_from_spec(spec)
spec.loader.exec_module(fixture)
source = fixture.source


def arguments(tmp_path, *extra):
    parser = argparse.ArgumentParser()
    parser.add_argument('--max-age-hours', type=float, default=0)
    parser.add_argument('--keep-latest', type=int, default=1)
    parser.add_argument('--keep-canonical-records', action='store_true')
    add_arguments(parser)
    return parser.parse_args(['--cursor-file', str(tmp_path/'cursor.json'), *extra])


def seed():
    for stamp, value in [('2025-01-01T00:00:00+00:00', 1), ('2025-01-02T00:00:00+00:00', 2)]:
        store.save_snapshot('stock_company', '000001.SZ', '2020-01-01', '2026-11-01',
                            [{'ts_code': '000001.SZ', 'employees': value}], captured_at=stamp)


def test_bounded_pages_resume_without_erasing_only_current_state(source, tmp_path):
    _, path = source
    seed()
    args = arguments(tmp_path, '--batches', '2', '--batch-snapshots', '1')
    result = run(args, store)
    assert result['deleted_records'] == 1 and result['batches_completed'] == 2
    assert json.loads(args.cursor_file.read_text())['cursor'] == result['next_cursor']
    assert store.snapshot('stock_company', '000001.SZ', '2020-01-01', '2026-11-01')[0]['employees'] == 2
    with closing(get_connection(db_path=path)) as conn:
        assert conn.execute('SELECT COUNT(*) AS n FROM open_market_record').fetchone()['n'] == 1


def test_dry_run_does_not_advance_real_cursor_or_delete(source, tmp_path):
    _, path = source
    seed()
    args = arguments(tmp_path, '--dry-run')
    result = run(args, store)
    assert result['would_delete_records'] == 1 and result['deleted_records'] == 0
    assert not args.cursor_file.exists()
    with closing(get_connection(db_path=path)) as conn:
        assert conn.execute('SELECT COUNT(*) AS n FROM open_market_record').fetchone()['n'] == 2


def test_invalid_batch_limit_fails_before_work(source, tmp_path):
    with pytest.raises(ValueError, match='batches'):
        run(arguments(tmp_path, '--batches', '101'), store)


def test_missing_index_is_a_failed_cli_task_not_a_fake_success(source, tmp_path):
    _, path = source
    with closing(get_connection(db_path=path)) as conn:
        conn.execute('DROP INDEX idx_open_market_snapshot_query')
        conn.commit()
    root = Path(__file__).resolve().parents[1]
    result = subprocess.run(
        [sys.executable, str(root/'scripts/open_market_runtime.py'), 'prune',
         '--cursor-file', str(tmp_path/'cursor.json')],
        env={**os.environ, 'DB_TYPE': 'sqlite', 'DB_SQLITE_PATH': path, 'PYTHONPATH': str(root)},
        text=True, capture_output=True)
    assert result.returncode == 1, result.stderr
    assert json.loads(result.stdout)['prune']['blocked_reason'] == 'missing_required_snapshot_indexes'
    assert not (tmp_path/'cursor.json').exists()
