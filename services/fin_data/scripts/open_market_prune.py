"""Resumable, bounded snapshot compaction; no table rebuild or data expiry."""
from __future__ import annotations

import fcntl
import json
import os
from pathlib import Path
import tempfile


def add_arguments(parser):
    parser.add_argument('--batch-snapshots', type=int, default=500)
    parser.add_argument('--max-records', type=int, default=50000)
    parser.add_argument('--max-bytes', type=int, default=32000000)
    parser.add_argument('--max-seconds', type=float, default=10)
    parser.add_argument('--batches', type=int, default=1)
    parser.add_argument('--cursor-file', type=Path, default=Path('data/open-market-prune-cursor.json'))
    parser.add_argument('--dry-run', action='store_true')


def _persist(path, cursor):
    descriptor, name = tempfile.mkstemp(prefix='.market-prune-', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'w') as stream:
            json.dump({'schema_version': 1, 'cursor': cursor}, stream)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        if os.path.exists(name):
            os.unlink(name)


def run(args, store):
    if not 1 <= args.batches <= 100:
        raise ValueError('batches must be between 1 and 100')
    path = args.cursor_file.resolve()
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(path.suffix + '.lock').open('a+') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError('Snapshot compaction cursor already in use') from None
        state = json.loads(path.read_text()) if path.exists() else {'schema_version': 1, 'cursor': None}
        if not isinstance(state, dict) or state.get('schema_version') != 1:
            raise ValueError('Invalid snapshot compaction cursor file')
        cursor = state.get('cursor')
        totals = {}
        last = None
        for index in range(args.batches):
            last = store.prune_snapshots(
                max_age_hours=args.max_age_hours, keep_latest=args.keep_latest,
                drop_canonical_records=not args.keep_canonical_records, cursor=cursor,
                batch_snapshots=args.batch_snapshots, max_records=args.max_records,
                max_bytes=args.max_bytes, max_seconds=args.max_seconds, dry_run=args.dry_run)
            for key in ('deleted_snapshots', 'deleted_records', 'converted_canonical_watermarks',
                        'created_history_archives', 'scanned_snapshots', 'verified_records',
                        'verified_bytes', 'would_delete_snapshots', 'would_delete_records'):
                totals[key] = totals.get(key, 0) + last.get(key, 0)
            totals['batches_completed'] = index + 1
            if last.get('blocked_reason'):
                totals['blocked_reason'] = last['blocked_reason']
                break
            cursor = last['next_cursor']
            if not args.dry_run:
                _persist(path, cursor)
            if not last['has_more']:
                break
        totals.update(next_cursor=cursor, has_more=bool(last and last.get('has_more')),
                      dry_run=args.dry_run, last_batch=last)
        return totals
