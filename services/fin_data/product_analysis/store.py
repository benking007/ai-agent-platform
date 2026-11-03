"""Bounded, shared SQLite cache for public product facts and immutable snapshots.

This database contains public facts only.  It is independent of the application's
user database; queries, user identifiers and model output are never recorded.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import threading
import time
import uuid
from contextlib import contextmanager
from pathlib import Path


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def digest(value):
    return hashlib.sha256(dumps(value).encode()).hexdigest()


class Store:
    def __init__(self, path=None, *, retention_days=7, max_rows=3000, max_bytes=64 * 1024 * 1024):
        self.path = str(path or os.getenv("PRODUCT_ANALYSIS_CACHE_PATH") or
                        Path(__file__).resolve().parent.parent / "data" / "product_analysis.sqlite")
        if retention_days <= 0 or max_rows <= 0 or max_bytes <= 0:
            raise ValueError("cache bounds must be positive")
        self.retention_seconds = retention_days * 86400
        self.max_rows, self.max_bytes = max_rows, max_bytes
        self._ready = False
        self._lock = threading.Lock()

    @contextmanager
    def connect(self):
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.path, timeout=5)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA busy_timeout=5000")
        with self._lock:
            if not self._ready:
                conn.execute("PRAGMA auto_vacuum=INCREMENTAL")
                conn.execute("PRAGMA journal_mode=WAL")
                conn.executescript("""
                    CREATE TABLE IF NOT EXISTS pa_modules (
                        cache_key TEXT PRIMARY KEY, payload_json TEXT NOT NULL,
                        fetched_at REAL NOT NULL, expires_at REAL NOT NULL, bytes INTEGER NOT NULL);
                    CREATE TABLE IF NOT EXISTS pa_snapshots (
                        snapshot_id TEXT PRIMARY KEY, payload_json TEXT NOT NULL,
                        created_at REAL NOT NULL, bytes INTEGER NOT NULL);
                    CREATE TABLE IF NOT EXISTS pa_resources (
                        cache_key TEXT PRIMARY KEY, payload_json TEXT NOT NULL,
                        fetched_at REAL NOT NULL, expires_at REAL NOT NULL, bytes INTEGER NOT NULL);
                    CREATE TABLE IF NOT EXISTS pa_leases (
                        cache_key TEXT PRIMARY KEY, owner TEXT NOT NULL, expires_at REAL NOT NULL);
                    CREATE TABLE IF NOT EXISTS pa_metrics (name TEXT PRIMARY KEY, value REAL NOT NULL);
                """)
                conn.commit()
                self._ready = True
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def module(self, key):
        return self._cached_payload("pa_modules", key)

    def resource(self, key):
        """Return an atomic response with cache metadata kept outside its body."""
        return self._cached_payload("pa_resources", key)

    def _cached_payload(self, table, key):
        with self.connect() as conn:
            row = conn.execute(f"SELECT * FROM {table} WHERE cache_key=?", (key,)).fetchone()
        if row is None:
            return None
        return {"payload": json.loads(row["payload_json"]), "fetched_at": row["fetched_at"],
                "expires_at": row["expires_at"]}

    def acquire(self, key, *, now, seconds):
        owner = uuid.uuid4().hex
        with self.connect() as conn:
            conn.execute("""INSERT INTO pa_leases VALUES (?,?,?) ON CONFLICT(cache_key)
                DO UPDATE SET owner=excluded.owner,expires_at=excluded.expires_at
                WHERE pa_leases.expires_at<=?""", (key, owner, now + seconds, now))
            row = conn.execute("SELECT owner FROM pa_leases WHERE cache_key=?", (key,)).fetchone()
        return owner if row and row["owner"] == owner else None

    def release(self, key, owner):
        with self.connect() as conn:
            conn.execute("DELETE FROM pa_leases WHERE cache_key=? AND owner=?", (key, owner))

    def put_module(self, key, payload, *, now, ttl, owner):
        return self._put_cached_payload("pa_modules", key, payload, now=now, ttl=ttl, owner=owner)

    def put_resource(self, key, payload, *, now, ttl, owner):
        return self._put_cached_payload("pa_resources", key, payload, now=now, ttl=ttl, owner=owner)

    def _put_cached_payload(self, table, key, payload, *, now, ttl, owner):
        encoded = dumps(payload)
        size = len(encoded.encode())
        if size > self.max_bytes:
            return False
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            lease = conn.execute("SELECT owner,expires_at FROM pa_leases WHERE cache_key=?", (key,)).fetchone()
            if not lease or lease["owner"] != owner or lease["expires_at"] <= now:
                return False  # a late worker must not overwrite a newer cache generation
            conn.execute(f"""INSERT INTO {table} VALUES (?,?,?,?,?) ON CONFLICT(cache_key)
                DO UPDATE SET payload_json=excluded.payload_json,fetched_at=excluded.fetched_at,
                expires_at=excluded.expires_at,bytes=excluded.bytes""", (key, encoded, now, now + ttl, size))
            self._prune(conn, now)
        return True

    def snapshot(self, snapshot_id, *, now=None):
        now = time.time() if now is None else now
        with self.connect() as conn:
            row = conn.execute("SELECT payload_json,created_at FROM pa_snapshots WHERE snapshot_id=?", (snapshot_id,)).fetchone()
        if not row or row["created_at"] < now - self.retention_seconds:
            return None
        return json.loads(row["payload_json"])

    def put_snapshot(self, payload, *, now):
        # The identifier binds exact module generations, not just subject/date.
        encoded = dumps(payload)
        size = len(encoded.encode())
        if size > self.max_bytes:
            raise ValueError("snapshot exceeds cache capacity")
        sid = digest(payload)
        with self.connect() as conn:
            conn.execute("INSERT OR IGNORE INTO pa_snapshots VALUES (?,?,?,?)", (sid, encoded, now, size))
            self._prune(conn, now, protect_snapshot=sid)
        return sid

    def _prune(self, conn, now, protect_snapshot=None):
        cutoff = now - self.retention_seconds
        conn.execute("DELETE FROM pa_modules WHERE fetched_at<?", (cutoff,))
        conn.execute("DELETE FROM pa_resources WHERE fetched_at<?", (cutoff,))
        conn.execute("DELETE FROM pa_snapshots WHERE created_at<?", (cutoff,))
        conn.execute("DELETE FROM pa_leases WHERE expires_at<=?", (now,))
        for table, key, timestamp in (("pa_modules", "cache_key", "fetched_at"),
                                      ("pa_resources", "cache_key", "fetched_at"),
                                      ("pa_snapshots", "snapshot_id", "created_at")):
            # Preserve the just-returned immutable ID even for equal timestamps.
            protected = protect_snapshot if table == "pa_snapshots" else None
            conn.execute(f"DELETE FROM {table} WHERE {key} IN (SELECT {key} FROM {table} "
                         f"ORDER BY ({key}=?) DESC,{timestamp} DESC,{key} DESC LIMIT -1 OFFSET ?)",
                         (protected, self.max_rows))
        total = conn.execute("SELECT (SELECT COALESCE(SUM(bytes),0) FROM pa_modules)+"
                             "(SELECT COALESCE(SUM(bytes),0) FROM pa_resources)+"
                             "(SELECT COALESCE(SUM(bytes),0) FROM pa_snapshots)").fetchone()[0]
        if total > self.max_bytes:
            rows = conn.execute("SELECT 'pa_modules' AS tbl,cache_key AS id,fetched_at AS ts,bytes FROM pa_modules "
                                "UNION ALL SELECT 'pa_resources',cache_key,fetched_at,bytes FROM pa_resources "
                                "UNION ALL SELECT 'pa_snapshots',snapshot_id,created_at,bytes FROM pa_snapshots ORDER BY ts").fetchall()
            for row in rows:
                if row["tbl"] == "pa_snapshots" and row["id"] == protect_snapshot:
                    continue
                key = "snapshot_id" if row["tbl"] == "pa_snapshots" else "cache_key"
                conn.execute(f"DELETE FROM {row['tbl']} WHERE {key}=?", (row["id"],))
                total -= row["bytes"]
                if total <= self.max_bytes:
                    break
        # Reclaim free pages in small bounded chunks rather than a blocking VACUUM.
        conn.execute("PRAGMA incremental_vacuum(64)")

    def record(self, **counts):
        with self.connect() as conn:
            for name, value in counts.items():
                conn.execute("INSERT INTO pa_metrics VALUES (?,?) ON CONFLICT(name) "
                             "DO UPDATE SET value=pa_metrics.value+excluded.value", (name, value))

    def monitor(self, *, now=None):
        now = time.time() if now is None else now
        with self.connect() as conn:
            self._prune(conn, now)
            counts = {r["name"]: r["value"] for r in conn.execute("SELECT * FROM pa_metrics")}
            states = {"ok": 0, "partial": 0, "unavailable": 0, "unsupported": 0, "error": 0, "expired": 0}
            for row in conn.execute("SELECT payload_json,expires_at FROM pa_modules"):
                status = "expired" if row["expires_at"] <= now else json.loads(row["payload_json"]).get("status", "error")
                states[status] = states.get(status, 0) + 1
            rows = {table: conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                    for table in ("pa_modules", "pa_resources", "pa_snapshots")}
            payload_bytes = conn.execute("SELECT (SELECT COALESCE(SUM(bytes),0) FROM pa_modules)+"
                                         "(SELECT COALESCE(SUM(bytes),0) FROM pa_resources)+"
                                         "(SELECT COALESCE(SUM(bytes),0) FROM pa_snapshots)").fetchone()[0]
            page_size = conn.execute("PRAGMA page_size").fetchone()[0]
            pages = conn.execute("PRAGMA page_count").fetchone()[0]
        return {"counts": counts, "module_states": states, "storage": {"module_rows": rows["pa_modules"],
                "resource_rows": rows["pa_resources"],
                "snapshot_rows": rows["pa_snapshots"], "payload_bytes": payload_bytes,
                "allocated_bytes": page_size * pages, "max_payload_bytes": self.max_bytes,
                "max_rows_per_table": self.max_rows, "retention_days": self.retention_seconds / 86400}}
