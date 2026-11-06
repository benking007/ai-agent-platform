"""Public data freshness projections from a bounded, operator-owned snapshot."""
from __future__ import annotations

import json
import math
from pathlib import Path
import re
import time


def runtime_status(filename, *, now=None):
    now = time.time() if now is None else now
    if not filename:
        return {"status": "unconfigured", "products": {}}
    if "," in str(filename):
        states = [runtime_status(part.strip(), now=now) for part in str(filename).split(",")]
        products = {}
        for state in states:
            for key, item in state["products"].items():
                previous = products.get(key)
                products[key] = item if previous is None else {**item,
                    "status": ('partial' if {previous.get('status'), item.get('status')} <= {'ready', 'partial'} and 'partial' in {previous.get('status'), item.get('status')} else 'ready' if previous.get('status') == item.get('status') == 'ready' else 'not_ready'),
                    "valid_until": min(previous.get("valid_until", 0), item.get("valid_until", 0))}
        return {"status": "ready" if states and all(state["status"] == "ready" for state in states) else "not_ready",
                "worker_status": "online" if states and all(state.get('worker_status') == 'online' for state in states) else 'offline',
                "products": products}
    try:
        path = Path(filename)
        if path.stat().st_size > 2_000_000:
            raise ValueError("status snapshot too large")
        body = json.loads(path.read_bytes())
        stamp = body["generated_at"]
        if isinstance(stamp, bool) or not isinstance(stamp, (int, float)) or not math.isfinite(stamp) or not 0 <= now - stamp <= 180:
            return {"status": "stale", "products": {}}
        products = body["products"]
        if not isinstance(products, dict) or len(products) > 300:
            raise ValueError("invalid runtime products")
        checked = {}
        for key, item in products.items():
            if not isinstance(key, str) or not re.fullmatch(r"api-[0-9]{3}", key) or not 1 <= int(key[4:]) <= 300 or not isinstance(item, dict):
                raise ValueError("invalid runtime identity")
            checked[key] = {name: item[name] for name in (
                "status", "last_success", "valid_until", "coverage_start", "coverage_end",
                "scope_count", "expected_scope_count", "row_count", "source", "method_version") if name in item}
            counts = item.get('scope_states', {})
            if isinstance(counts, dict):
                checked[key]['scope_states'] = {name: counts[name] for name in
                    ('pending', 'ready', 'partial', 'failed', 'not_disclosed', 'not_applicable')
                    if type(counts.get(name)) is int and counts[name] >= 0}
            universe = item.get('universe', {})
            if isinstance(universe, dict):
                checked[key]['universe'] = {name: value for name, value in universe.items()
                    if re.fullmatch(r'[a-z_]{1,64}', name) and type(value) in (int, bool)
                    and (type(value) is bool or value >= 0)}
            expiry = checked[key].get("valid_until", 0)
            if isinstance(expiry, bool) or not isinstance(expiry, (int, float)) or not math.isfinite(expiry) or expiry <= now:
                checked[key]["status"] = "stale"
        healthy = body.get("status") == "ready" and bool(checked) and all(x.get("status") == "ready" for x in checked.values())
        return {"status": "ready" if healthy else "not_ready", "worker_status": "online", "generated_at": stamp, "products": checked}
    except (OSError, ValueError, TypeError, KeyError):
        return {"status": "unavailable", "products": {}}


def decorate_catalog(value, runtime):
    def decorate(item):
        return {**item, "dataReadiness": runtime["products"].get(item["id"], {"status": "uncollected"})}
    if "operations" in value:
        return {**value, "runtimeStatus": runtime["status"], "operations": [decorate(item) for item in value["operations"]]}
    return decorate(value)
