"""Persistent snapshots, immutable evidence and scope-level ingestion state (MySQL/SQLite)."""
from __future__ import annotations

import base64
import hashlib
import json
import threading
import time
import uuid
from datetime import datetime
from zoneinfo import ZoneInfo

from core.db_connection import execute_schema, get_connection

SCHEMA = """
CREATE TABLE IF NOT EXISTS kaipanla_evidence (
    evidence_id VARCHAR(40) PRIMARY KEY,
    cache_key VARCHAR(64) NOT NULL,
    dataset VARCHAR(40) NOT NULL,
    params_json TEXT NOT NULL,
    response_sha256 VARCHAR(64) NOT NULL,
    raw_body_json TEXT NOT NULL,
    http_status INTEGER NOT NULL,
    latency_ms INTEGER NOT NULL,
    fetched_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS kaipanla_snapshots (
    cache_key VARCHAR(64) PRIMARY KEY,
    dataset VARCHAR(40) NOT NULL,
    scope_key VARCHAR(80) NOT NULL,
    requested_date VARCHAR(10),
    payload_json TEXT NOT NULL,
    fetched_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS kaipanla_ingestion (
    cache_key VARCHAR(64) PRIMARY KEY,
    dataset VARCHAR(40) NOT NULL,
    scope_key VARCHAR(80) NOT NULL,
    requested_date VARCHAR(10),
    result_state VARCHAR(30) NOT NULL,
    reason_code VARCHAR(50),
    reason TEXT,
    last_attempt_at REAL NOT NULL,
    last_success_at REAL,
    attempts INTEGER NOT NULL,
    successes INTEGER NOT NULL,
    consecutive_failures INTEGER NOT NULL,
    details_json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS kaipanla_collection_lease (
    lease_key VARCHAR(40) PRIMARY KEY,
    owner_id VARCHAR(40) NOT NULL,
    expires_at REAL NOT NULL
);
"""


def dumps(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False)


def query_key(dataset: str, scope: str, requested_date: str | None) -> str:
    return hashlib.sha256(dumps([dataset, scope, requested_date]).encode()).hexdigest()


class Store:
    def __init__(self, connection=None):
        self.connection = connection or get_connection
        self._ready, self._lock = False, threading.Lock()

    def connect(self):
        conn = self.connection()
        try:
            with self._lock:
                if not self._ready:
                    execute_schema(conn, SCHEMA)
                    conn.commit()
                    self._ready = True
            return conn
        except Exception:
            conn.close()
            raise

    def evidence(self, dataset, key, params, response):
        eid = uuid.uuid4().hex
        conn = self.connect()
        try:
            conn.execute("INSERT INTO kaipanla_evidence VALUES (?,?,?,?,?,?,?,?,?)", (
                eid, key, dataset, dumps(params), hashlib.sha256(response.body).hexdigest(),
                base64.b64encode(response.body).decode(), response.http_status, response.latency_ms, response.fetched_at))
            conn.commit()
        finally:
            conn.close()
        return eid

    def record(self, dataset, scope, requested_date, *, state, reason_code=None, reason=None, payload=None, details=None, now=None):
        now = time.time() if now is None else now
        key = query_key(dataset, scope, requested_date)
        success = payload is not None
        conn = self.connect()
        try:
            # SQL counters are atomic across workers; a failure never replaces the last good snapshot.
            conn.execute("""INSERT INTO kaipanla_ingestion
                (cache_key,dataset,scope_key,requested_date,result_state,reason_code,reason,last_attempt_at,last_success_at,attempts,successes,consecutive_failures,details_json)
                VALUES (?,?,?,?,?,?,?,?,?,1,?,?,?)
                ON CONFLICT(cache_key) DO UPDATE SET
                  result_state=excluded.result_state, reason_code=excluded.reason_code, reason=excluded.reason,
                  last_attempt_at=excluded.last_attempt_at,
                  last_success_at=COALESCE(excluded.last_success_at,kaipanla_ingestion.last_success_at),
                  attempts=kaipanla_ingestion.attempts+1, successes=kaipanla_ingestion.successes+excluded.successes,
                  consecutive_failures=CASE WHEN excluded.successes=1 THEN 0 ELSE kaipanla_ingestion.consecutive_failures+1 END,
                  details_json=excluded.details_json""", (
                key, dataset, scope, requested_date, state, reason_code, reason, now, now if success else None,
                int(success), 0 if success else 1, dumps(details or {})))
            if success:
                conn.execute("""INSERT INTO kaipanla_snapshots VALUES (?,?,?,?,?,?)
                    ON CONFLICT(cache_key) DO UPDATE SET payload_json=excluded.payload_json, fetched_at=excluded.fetched_at""",
                    (key, dataset, scope, requested_date, dumps(payload), now))
            conn.commit()
        finally:
            conn.close()

    def snapshot(self, dataset, scope, requested_date=None):
        conn = self.connect()
        try:
            row = conn.execute("SELECT payload_json,fetched_at FROM kaipanla_snapshots WHERE cache_key=?",
                               (query_key(dataset, scope, requested_date),)).fetchone()
            return {"payload": json.loads(row["payload_json"]), "fetched_at": row["fetched_at"]} if row else None
        finally:
            conn.close()

    def records(self):
        conn = self.connect()
        try:
            return [dict(row) for row in conn.execute("SELECT * FROM kaipanla_ingestion ORDER BY last_attempt_at DESC").fetchall()]
        finally:
            conn.close()

    def status(self, dataset, scope, requested_date=None):
        conn = self.connect()
        try:
            row = conn.execute("SELECT * FROM kaipanla_ingestion WHERE cache_key=?", (query_key(dataset, scope, requested_date),)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def related_stock_scopes(self, symbol, requested_date):
        """Discover cached pools from this stock's observed concepts, never fetch.

        Concepts supply candidate pool IDs only. Evidence must come from a
        separate snapshot with the actual requested date and stock code.
        This never establishes historical concept membership or full coverage.
        """
        from .registry import TAG_NAMES
        cached = self.snapshot("stock_plates", symbol, None)
        info = {"basis": "observed_related_plates", "certified": False, "cached_scopes": 0,
                "reason_code": "stock_plates_not_collected"}
        if not cached:
            return [], info
        payload = cached["payload"]
        observed_day = datetime.fromtimestamp(cached["fetched_at"], ZoneInfo("Asia/Shanghai")).date().isoformat()
        if payload.get("requested_symbol") != symbol or payload.get("scope_binding") != "request_evidence":
            return [], {**info, "reason_code": "stock_plate_binding_unverified"}
        plates = list(dict.fromkeys(row["plate_id"] for row in payload.get("items", []) if "plate_id" in row))
        all_keys = [key for plate in plates[:200] for key in [plate, *[f"{plate}:{tag}" for tag in TAG_NAMES]]]
        if not all_keys:
            return [], {**info, "reason_code": "stock_plates_empty"}
        conn = self.connect()
        try:
            marks = ",".join("?" for _ in all_keys)
            rows = conn.execute(f"""SELECT dataset,scope_key FROM kaipanla_snapshots
                WHERE requested_date=? AND dataset IN ('members','institution_ranking','tag_stocks')
                AND scope_key IN ({marks}) ORDER BY dataset,scope_key LIMIT 501""", (requested_date, *all_keys)).fetchall()
        finally:
            conn.close()
        scopes = [(row["dataset"], row["scope_key"]) for row in rows[:500]]
        return scopes, {**info, "reason_code": "concept_observation_not_universe_proof" if observed_day == requested_date else "historical_plate_membership_unverified", "observed_date": observed_day,
                        "observed_plates": len(plates), "cached_scopes": len(scopes), "truncated": len(plates) > 200 or len(rows) > 500}

    def stock_observations(self, scopes, symbol, requested_date):
        """One connection, bounded configured scopes; never treat absence as global.

        Existing snapshots remain the truth. Iterate one payload at a time so
        aggregation does not keep every plate's full stock pool in memory.
        """
        conn = self.connect()
        observations = []
        try:
            for dataset, scope in scopes:
                key = query_key(dataset, scope, requested_date)
                row = conn.execute("""SELECT s.payload_json,s.fetched_at,i.result_state,i.reason_code
                    FROM kaipanla_snapshots s LEFT JOIN kaipanla_ingestion i ON s.cache_key=i.cache_key
                    WHERE s.cache_key=?""", (key,)).fetchone()
                if not row:
                    state = conn.execute("SELECT result_state,reason_code FROM kaipanla_ingestion WHERE cache_key=?", (key,)).fetchone()
                    observations.append({"dataset": dataset, "scope": scope, "available": False,
                                         "last_attempt_status": state["result_state"] if state else "not_collected",
                                         "reason_code": state["reason_code"] if state else "never_collected"})
                    continue
                payload = json.loads(row["payload_json"])
                matches = [item for item in payload.get("items", []) if item.get("symbol") == symbol]
                observations.append({"dataset": dataset, "scope": scope, "available": True,
                                     "metadata": {k: v for k, v in payload.items() if k != "items"},
                                     "items": matches, "fetched_at": row["fetched_at"],
                                     "last_attempt_status": row["result_state"], "reason_code": row["reason_code"]})
        finally:
            conn.close()
        return observations

    def acquire(self, *, now=None):
        now, owner = time.time() if now is None else now, uuid.uuid4().hex
        conn = self.connect()
        try:
            conn.execute("INSERT OR IGNORE INTO kaipanla_collection_lease VALUES ('collector','',0)")
            cur = conn.execute("UPDATE kaipanla_collection_lease SET owner_id=?,expires_at=? WHERE lease_key='collector' AND expires_at<=?", (owner, now + 1500, now))
            conn.commit()
            return owner if cur.rowcount == 1 else None
        finally:
            conn.close()

    def release(self, owner):
        conn = self.connect()
        try:
            conn.execute("UPDATE kaipanla_collection_lease SET expires_at=0 WHERE lease_key='collector' AND owner_id=?", (owner,))
            conn.commit()
        finally:
            conn.close()

    def renew(self, owner, *, now=None):
        now = time.time() if now is None else now
        conn = self.connect()
        try:
            cur = conn.execute("UPDATE kaipanla_collection_lease SET expires_at=? WHERE lease_key='collector' AND owner_id=? AND expires_at>?", (now + 1500, owner, now))
            conn.commit()
            return cur.rowcount == 1
        finally:
            conn.close()
