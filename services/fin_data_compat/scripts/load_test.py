#!/usr/bin/env python3
"""Bounded read-only HTTP load/soak acceptance. Key is only read from the environment."""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
import json
import math
import os
from pathlib import Path
import statistics
import time
from urllib.parse import urlsplit

import httpx


def quantile(values, probability):
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, max(0, math.ceil(len(ordered) * probability) - 1))]


async def execute(args, key):
    origin = args.origin.rstrip("/")
    parts = urlsplit(origin)
    if parts.scheme not in {"http", "https"} or parts.username or parts.password or parts.query or parts.fragment:
        raise ValueError("invalid target origin")
    if parts.scheme == "http" and parts.hostname not in {"127.0.0.1", "localhost", "::1"}:
        raise ValueError("use HTTPS outside loopback")
    case = json.loads(args.case.read_text())
    if not case["path"].startswith("/api/compat/v1/") or ".." in case["path"] or case["method"] not in {"GET", "POST"}:
        raise ValueError("load only declared read product operations")
    semaphore = asyncio.Semaphore(args.concurrency)
    latency, health_latency, statuses, codes, traces, errors = [], [], Counter(), Counter(), set(), []
    started = time.monotonic()
    deadline = started + args.duration
    async with httpx.AsyncClient(timeout=30, limits=httpx.Limits(max_connections=args.concurrency + 2)) as client:
        async def one():
            async with semaphore:
                before = time.monotonic()
                try:
                    response = await client.request(case["method"], origin + case["path"], headers={"apiKey": key},
                        **({"json": case["parameters"]} if case["method"] == "POST" else {"params": case["parameters"]}))
                    body = response.json()
                    statuses[str(response.status_code)] += 1
                    codes[str(body.get("code"))] += 1
                    trace = response.headers.get("X-Trace-ID")
                    if not trace or trace in traces:
                        errors.append("missing_or_duplicate_trace")
                    traces.add(trace)
                except (httpx.HTTPError, ValueError):
                    errors.append("transport_or_json_failure")
                latency.append(time.monotonic() - before)
        async def probe():
            while time.monotonic() < deadline:
                before = time.monotonic()
                try:
                    result = await client.get(origin + "/live")
                    if result.status_code != 200 or result.json().get("service") != "fin-data-compat":
                        errors.append("liveness_failure")
                except (httpx.HTTPError, ValueError):
                    errors.append("liveness_failure")
                health_latency.append(time.monotonic() - before)
                await asyncio.sleep(0.5)
        health = asyncio.create_task(probe())
        tasks, count = set(), 0
        while time.monotonic() < deadline:
            if len(tasks) < args.concurrency * 2:
                task = asyncio.create_task(one())
                tasks.add(task)
                task.add_done_callback(tasks.discard)
                count += 1
            await asyncio.sleep(1 / args.rps)
        await asyncio.gather(*tasks)
        await health
    elapsed = time.monotonic() - started
    success = statuses.get("200", 0)
    report = {"scope": "bounded HTTP requests against an explicitly configured deployment", "duration_seconds": elapsed,
              "requests": count, "concurrency": args.concurrency, "requested_rps": args.rps, "throughput_rps": count / elapsed,
              "http_statuses": dict(statuses), "business_codes": dict(codes), "latency_seconds": {
                  "median": statistics.median(latency) if latency else None, "p95": quantile(latency, .95),
                  "p99": quantile(latency, .99), "max": max(latency, default=None)},
              "liveness_p99_seconds": quantile(health_latency, .99), "errors": dict(Counter(errors)),
              "passed": bool(count) and success == count and not errors and quantile(latency, .95) <= args.max_p95
                        and quantile(health_latency, .99) <= 1.0}
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps({"passed": report["passed"], "requests": count, "p95": quantile(latency, .95)}, ensure_ascii=False))
    return 0 if report["passed"] else 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--origin", required=True)
    parser.add_argument("--case", required=True, type=Path)
    parser.add_argument("--duration", type=int, default=60)
    parser.add_argument("--concurrency", type=int, default=8)
    parser.add_argument("--rps", type=float, default=2)
    parser.add_argument("--max-p95", type=float, default=5)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    key = os.getenv("COMPAT_LOAD_API_KEY", "")
    if not key or not 5 <= args.duration <= 3600 or not 1 <= args.concurrency <= 64 or not 0 < args.rps <= 100:
        parser.error("set COMPAT_LOAD_API_KEY; duration 5..3600, concurrency 1..64 and rps within 0..100")
    raise SystemExit(asyncio.run(execute(args, key)))


if __name__ == "__main__":
    main()
