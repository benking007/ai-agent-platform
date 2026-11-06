"""Durable, bounded-cardinality request diagnostics shared by all API workers."""
from __future__ import annotations

import time

BUCKETS = (0.05, 0.1, 0.25, 0.5, 1, 2.5, 5, 10, 30, 180)
DDL = (
    """CREATE TABLE IF NOT EXISTS request_outcomes (
       trace_id VARCHAR(64) PRIMARY KEY, reservation_id VARCHAR(64),
       reference_id VARCHAR(24) NOT NULL, upstream VARCHAR(16) NOT NULL,
       http_status INTEGER NOT NULL, business_code INTEGER NOT NULL,
       duration_us BIGINT NOT NULL, recorded_at DOUBLE NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS request_metrics (
       reference_id VARCHAR(24) NOT NULL, upstream VARCHAR(16) NOT NULL,
       http_status INTEGER NOT NULL, business_code INTEGER NOT NULL,
       bucket INTEGER NOT NULL, request_count BIGINT NOT NULL, duration_us BIGINT NOT NULL,
       PRIMARY KEY(reference_id, upstream, http_status, business_code, bucket))""",
)


def record(conn, *, trace_id, reservation_id, reference_id, upstream, status, code, elapsed):
    """Call in the accounting transaction; a retried trace cannot count twice."""
    if conn.execute("SELECT 1 FROM request_outcomes WHERE trace_id=?", (trace_id,)).fetchone():
        return
    micros = max(0, int(elapsed * 1_000_000))
    bucket = next((i for i, bound in enumerate(BUCKETS) if elapsed <= bound), len(BUCKETS))
    conn.execute("INSERT INTO request_outcomes VALUES(?,?,?,?,?,?,?,?)",
                 (trace_id, reservation_id, reference_id, upstream, status, code, micros, time.time()))
    suffix = (" ON DUPLICATE KEY UPDATE request_count=request_count+1,duration_us=duration_us+VALUES(duration_us)"
              if conn.mysql else
              " ON CONFLICT(reference_id,upstream,http_status,business_code,bucket) DO UPDATE SET "
              "request_count=request_count+1,duration_us=duration_us+excluded.duration_us")
    conn.execute("INSERT INTO request_metrics VALUES(?,?,?,?,?,1,?)" + suffix,
                 (reference_id, upstream, status, code, bucket, micros))


def prometheus(rows):
    """Counters are SQL aggregates, so scraping any worker yields the same totals."""
    groups = {}
    for row in rows:
        key = tuple(row[name] for name in ("reference_id", "upstream", "http_status", "business_code"))
        groups.setdefault(key, {})[row["bucket"]] = row
    lines = ["# TYPE fin_data_requests_total counter", "# TYPE fin_data_request_seconds histogram"]
    for (reference, upstream, status, code), buckets in sorted(groups.items()):
        # All labels are registry constants or integers, never URLs, accounts or credentials.
        labels = f'api="{reference}",upstream="{upstream}",status="{status}",code="{code}"'
        total = sum(row["request_count"] for row in buckets.values())
        lines.append(f"fin_data_requests_total{{{labels}}} {total}")
        cumulative = 0
        for i, bound in enumerate((*BUCKETS, "+Inf")):
            cumulative += buckets.get(i, {}).get("request_count", 0)
            lines.append(f'fin_data_request_seconds_bucket{{{labels},le="{bound}"}} {cumulative}')
        lines.append(f"fin_data_request_seconds_count{{{labels}}} {total}")
        lines.append(f"fin_data_request_seconds_sum{{{labels}}} "
                     f"{sum(row['duration_us'] for row in buckets.values()) / 1_000_000:.6f}")
    return "\n".join(lines) + "\n"
