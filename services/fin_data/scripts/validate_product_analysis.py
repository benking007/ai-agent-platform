#!/usr/bin/env python3
r"""Read-only cost/cache acceptance runner for product-analysis APIs.

Examples::

    python scripts/validate_product_analysis.py --base-url http://127.0.0.1:8000 \
        --after-seconds 16 --output /tmp/product-analysis-acceptance.json
    python scripts/validate_product_analysis.py --base-url http://127.0.0.1:8000 \
        --symbol 600570 --phases cold,warm --sections valuation,ownership \
        --output /tmp/product-analysis-600570.json

"Cold" means this runner's first observation, not a cache flush. This script
never calls collection, refresh, administration, OnePage interpretation or LLM
routes. Authentication is read without creating/modifying the token file.
"""
from __future__ import annotations

import argparse
import base64
from datetime import datetime, timezone
import hashlib
import errno
import json
import math
import os
from pathlib import Path
import re
import socket
import tempfile
import time
from urllib.parse import urlsplit

import httpx


API = "/api/v1/composite/product-analysis"
DEFAULT_SYMBOLS = ("600570", "002155", "600036", "00700.HK", "AAPL")
MODULES = ("quote", "fundamentals", "valuation", "events", "ownership", "technicals", "specialty")
PHASES = ("cold", "warm", "after")


def utc_now():
    return datetime.now(timezone.utc).isoformat()


def load_token(token_file=None):
    token = os.getenv("FIN_DATA_TOKEN", "").strip().strip("'\"")
    if token:
        return token, "environment"
    path = Path(token_file or os.getenv("FIN_DATA_TOKEN_FILE") or Path.home() / ".fin-data" / "token").expanduser()
    try:
        token = path.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        if token_file:
            raise ValueError("The configured token file does not exist.") from None
        return "", "none"
    except OSError:
        raise ValueError("The configured token file could not be read.") from None
    return (token, "file") if token else ("", "none")


def redact(value, token):
    if isinstance(value, str):
        return value.replace(token, "[REDACTED]") if token else value
    if isinstance(value, dict):
        secret_fields = {"authorization", "x-fin-data-token", "cookie", "set-cookie", "password",
                         "access_token", "refresh_token", "api_key"}
        return {str(key): "[REDACTED]" if str(key).lower() in secret_fields else redact(item, token)
                for key, item in value.items()}
    if isinstance(value, list):
        return [redact(item, token) for item in value]
    return value


def module_summary(module):
    if not isinstance(module, dict):
        return {"status": "invalid_contract", "metrics_count": 0, "items_count": 0}
    metrics = module.get("metrics") if isinstance(module.get("metrics"), list) else []
    items = module.get("items") if isinstance(module.get("items"), list) else []
    result = {key: module.get(key) for key in ("status", "as_of", "fetched_at", "expires_at", "version_id",
              "stale", "cache_stale", "analysis_ready", "missing", "limitations") if key in module}
    result.update({"metrics_count": len(metrics), "items_count": len(items),
                   "metric_keys": [m.get("key") for m in metrics if isinstance(m, dict)],
                   "metric_periods": list(dict.fromkeys(str(m.get("period")) for m in metrics
                                                        if isinstance(m, dict) and m.get("period") is not None))})
    return result


def summarize(body):
    if not isinstance(body, dict):
        return {"status": "invalid_contract"}
    result = {key: body.get(key) for key in ("status", "subject", "snapshot_id", "focus", "missing_modules",
               "available_sections", "cache", "usage", "section", "offset", "total", "next_offset") if key in body}
    if isinstance(body.get("modules"), dict):
        result["modules"] = {name: module_summary(module) for name, module in body["modules"].items()}
    if isinstance(body.get("data"), dict):
        result["data"] = module_summary(body["data"])
    if "counts" in body:
        result.update({key: body[key] for key in ("counts", "module_states", "storage", "health", "state_token",
                      "cache_hit_ratio", "mean_latency_ms", "partial_response_ratio", "module_error_ratio") if key in body})
    return result


def business_complete(body):
    # HTTP 200 is transport success. Partial/unsupported/unavailable never
    # become a successful complete research result in this audit.
    if not isinstance(body, dict) or body.get("status") != "ok" or body.get("missing_modules"):
        return False
    modules = list((body.get("modules") or {}).values()) if isinstance(body.get("modules"), dict) else []
    if isinstance(body.get("data"), dict):
        modules.append(body["data"])
    return bool(modules) and all(isinstance(module, dict) and module.get("status") == "ok" and not module.get("missing")
               and not module.get("stale") and not module.get("cache_stale") for module in modules)


def semantic_checks(body, symbol=None):
    if not isinstance(body, dict):
        return {"valid_json_object": False}
    modules = dict(body.get("modules") or {}) if isinstance(body.get("modules"), dict) else {}
    if isinstance(body.get("data"), dict):
        modules[body.get("section") or "section"] = body["data"]
    checks = {"partial_not_marked_complete": not (body.get("status") == "partial" and business_complete(body)),
              "no_ready_claim_with_missing_modules": not (body.get("ready") is True and body.get("missing_modules"))}
    if symbol and body.get("subject"):
        actual = str(body["subject"].get("symbol") or "").upper()
        expected = symbol.upper()
        checks["identity_matches_requested"] = actual == expected or actual.split(".")[0] == expected
    for name, module in modules.items():
        if not isinstance(module, dict):
            checks[f"{name}_contract_valid"] = False
            continue
        if module.get("analysis_ready") is False:
            checks[f"{name}_incomplete_not_promoted"] = module.get("status") != "ok"
        for metric in module.get("metrics") or []:
            if isinstance(metric, dict) and str(metric.get("key") or "").startswith("forward_pe_"):
                basis = metric.get("basis") or {}
                checks[f"{name}_{metric['key']}_dated_basis"] = bool(
                    metric.get("period") and basis.get("price_as_of") and basis.get("forecast_as_of"))
    return checks


def network_reason(exc):
    """Classify failures without preserving potentially credential-bearing text."""
    pending, seen = [exc], set()
    for _ in range(16):
        if not pending:
            break
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, socket.gaierror):
            return "dns_resolution_failed"
        code = getattr(current, "errno", None)
        if code == errno.ECONNREFUSED:
            return "connection_refused"
        if code in {errno.EACCES, errno.EPERM}:
            return "network_restricted"
        if code in {errno.ENETUNREACH, errno.EHOSTUNREACH}:
            return "network_unreachable"
        pending.extend(item for item in (getattr(current, "__cause__", None), getattr(current, "__context__", None)) if item is not None)
        pending.extend(getattr(current, "exceptions", ()) or ())
    text = str(exc).lower()
    if "connection refused" in text:
        return "connection_refused"
    if "operation not permitted" in text or "permission denied" in text:
        return "network_restricted"
    if "network is unreachable" in text or "no route to host" in text:
        return "network_unreachable"
    return "proxy_error" if isinstance(exc, httpx.ProxyError) else "connection_failed"


class Runner:
    def __init__(self, client, *, base_url, token="", timeout=30, max_seconds=180, sleep=time.sleep):
        self.client, self.base_url, self.token = client, base_url.rstrip("/"), token
        self.timeout, self.sleep = timeout, sleep
        self.deadline = time.monotonic() + max_seconds
        self.records = []

    def request(self, kind, path, *, phase, symbol=None, params=None):
        if path not in {API, API + "/section", API + "/monitor"}:
            raise ValueError("Only read-only product-analysis endpoints are allowed.")
        record = {"kind": kind, "phase": phase, "symbol": symbol, "path": path, "params": dict(params or {}),
                  "started_at": utc_now(), "http_status": None, "response_bytes": 0, "transport_ok": False,
                  "business_complete": False}
        started = time.monotonic()
        remaining = self.deadline - started
        if remaining <= 0:
            record.update({"status": "not_tested", "error": "overall_time_budget_exhausted", "elapsed_ms": 0,
                           "action": "Run the remaining symbols/phases separately or increase --max-seconds."})
            self.records.append(record)
            return record
        try:
            headers = {"X-Fin-Data-Token": self.token} if self.token else {}
            response = self.client.get(self.base_url + path, params=params, headers=headers, timeout=min(self.timeout, remaining),
                                       follow_redirects=False)
            raw = response.content
            record.update({"http_status": response.status_code, "response_bytes": len(raw),
                           "response_sha256": hashlib.sha256(raw).hexdigest(),
                           "transport_ok": 200 <= response.status_code < 300})
            # Exact response bytes are retained unless they contain the active
            # credential. No request headers or token paths enter the artifact.
            clean_raw = raw.replace(self.token.encode(), b"[REDACTED]") if self.token else raw
            record["raw_body_base64"] = base64.b64encode(clean_raw).decode()
            record["raw_body_redacted"] = clean_raw != raw
            try:
                original = response.json()
                body = redact(original, self.token)
                json.dumps(body, allow_nan=False)
                if original != body:
                    clean_raw = json.dumps(body, ensure_ascii=False, allow_nan=False).encode()
                    record["raw_body_base64"] = base64.b64encode(clean_raw).decode()
                    record["raw_body_redacted"] = True
            except (ValueError, UnicodeError):
                body = None
            record["response_json"] = body
            record["summary"] = summarize(body)
            record["semantic_checks"] = semantic_checks(body, symbol)
            record["status"] = (body.get("status", "invalid_contract") if isinstance(body, dict) else "invalid_json") if record["transport_ok"] else "http_error"
            record["business_complete"] = record["transport_ok"] and business_complete(body)
            if response.status_code in {401, 403}:
                record["action"] = "Configure the existing FIN_DATA_TOKEN or FIN_DATA_TOKEN_FILE for this service."
            elif response.status_code == 404:
                record["action"] = "Confirm the base URL and deploy the product-analysis routes."
            elif response.status_code >= 500:
                record["action"] = "Inspect fin-data service health and its data dependencies."
        except httpx.TimeoutException:
            record["status"], record["error"] = "timeout", "request_timeout"
            record["action"] = "Confirm the service base URL, health, and request timeout."
        except httpx.RequestError as exc:
            record["status"], record["error"] = "network_error", network_reason(exc)
            record["action"] = ("Network policy denied this connection; run on the deployment machine or a permitted network."
                                if record["error"] == "network_restricted" else
                                "Start fin-data or provide a reachable --base-url and required network access.")
        except Exception as exc:
            # Exception text may contain auth headers or query parameters.
            record["status"], record["error"] = "client_error", type(exc).__name__
        record["elapsed_ms"] = round((time.monotonic() - started) * 1000, 3)
        self.records.append(record)
        return record

    def preflight(self):
        # Missing required query fields validate route availability without
        # performing identity resolution or acquiring product-data modules.
        for path, expected in ((API + "/monitor", 200), (API, 422), (API + "/section", 422)):
            record = self.request("preflight", path, phase="preflight")
            record["expected_http_status"] = expected
            record["route_reachable"] = record["http_status"] == expected
        return self.records

    def run(self, *, symbols, phases, focus="overview", sections=("valuation",), after_seconds=None):
        self.request("monitor", API + "/monitor", phase="before")
        for phase in phases:
            if phase == "after" and after_seconds:
                self.sleep(min(after_seconds, max(0, self.deadline - time.monotonic())))
            label = f"{after_seconds:g}s_after" if phase == "after" else phase
            for symbol in symbols:
                record = self.request("product", API, phase=label, symbol=symbol,
                                      params={"query": symbol, "focus": focus})
                body = record.get("response_json")
                sid = body.get("snapshot_id") if isinstance(body, dict) else None
                if record["transport_ok"] and sid:
                    for section in sections:
                        page = self.request("section", API + "/section", phase=label, symbol=symbol,
                                            params={"snapshot_id": sid, "section": section, "offset": 0, "limit": 10})
                        page_body = page.get("response_json")
                        # A lazy section may derive a new exact snapshot.
                        if isinstance(page_body, dict) and page_body.get("snapshot_id"):
                            sid = page_body["snapshot_id"]
            self.request("monitor", API + "/monitor", phase=label)
        return self.records


def write_report(path, report):
    path = Path(path).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_path = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    temp = Path(temp_path)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(report, handle, ensure_ascii=False, indent=2, allow_nan=False)
            handle.write("\n")
        os.chmod(temp, 0o600)
        os.replace(temp, path)
    finally:
        if temp.exists():
            temp.unlink()


def build_parser():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    parser.add_argument("--output", required=True, help="Local JSON audit artifact, created with mode 0600")
    parser.add_argument("--symbols", default=",".join(DEFAULT_SYMBOLS), help="Comma-separated product codes")
    parser.add_argument("--symbol", action="append", help="Only these symbols; repeatable, overrides --symbols")
    parser.add_argument("--phases", help="Comma-separated cold,warm,after; default cold,warm plus after if configured")
    parser.add_argument("--after-seconds", type=float, help="Wait 0..60 seconds before after phase; opt-in")
    parser.add_argument("--focus", choices=("overview", "fundamental", "trading", "risk"), default="overview")
    parser.add_argument("--sections", default="valuation", help="Comma-separated section names; empty string skips sections")
    parser.add_argument("--timeout", type=float, default=30, help="HTTP timeout in seconds, 0 < timeout <= 60")
    parser.add_argument("--max-seconds", type=float, default=180, help="Total run budget, 0 < budget <= 600; preflight capped at 60")
    parser.add_argument("--token-file", help="Existing token file; FIN_DATA_TOKEN takes precedence")
    parser.add_argument("--preflight-only", action="store_true", help="Check all three routes without loading product modules")
    return parser


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    base = urlsplit(args.base_url)
    if base.scheme not in {"http", "https"} or not base.hostname or base.username or base.password or base.query or base.fragment:
        parser.error("--base-url must be an HTTP(S) service URL without credentials, query, or fragment")
    if not math.isfinite(args.timeout) or not 0 < args.timeout <= 60:
        parser.error("--timeout must be greater than 0 and no more than 60")
    if not math.isfinite(args.max_seconds) or not 0 < args.max_seconds <= 600:
        parser.error("--max-seconds must be greater than 0 and no more than 600")
    if args.after_seconds is not None and (not math.isfinite(args.after_seconds) or not 0 <= args.after_seconds <= 60):
        parser.error("--after-seconds must be between 0 and 60")
    symbols = list(dict.fromkeys(args.symbol or [s.strip() for s in args.symbols.split(",") if s.strip()]))
    if not symbols or any(not re.fullmatch(r"[A-Za-z0-9.\-]{1,40}", s) for s in symbols):
        parser.error("--symbols must contain product codes, with an optional market suffix")
    phases = [p.strip() for p in args.phases.split(",")] if args.phases else ["cold", "warm"] + (["after"] if args.after_seconds is not None else [])
    if not phases or any(p not in PHASES for p in phases) or len(set(phases)) != len(phases):
        parser.error("--phases must be unique values from cold,warm,after")
    if "after" in phases and args.after_seconds is None:
        parser.error("--after-seconds is required for the after phase")
    sections = list(dict.fromkeys(s.strip() for s in args.sections.split(",") if s.strip()))
    if any(s not in MODULES for s in sections):
        parser.error("--sections must contain known research module names")
    try:
        token, token_source = load_token(args.token_file)
    except ValueError as exc:
        parser.error(str(exc))
    started = utc_now()
    with httpx.Client(trust_env=False) as client:
        mocked = isinstance(getattr(client, "_transport", None), httpx.MockTransport)
        mode = ("mock_preflight" if args.preflight_only else "mock_http") if mocked else (
            "preflight" if args.preflight_only else "live_http")
        runner = Runner(client, base_url=args.base_url, token=token, timeout=args.timeout,
                        max_seconds=min(60, args.max_seconds) if args.preflight_only else args.max_seconds)
        records = runner.preflight() if args.preflight_only else runner.run(
            symbols=symbols, phases=phases, focus=args.focus, sections=sections, after_seconds=args.after_seconds)
    products = [r for r in records if r["kind"] == "product"]
    summary = {"mode": mode, "product_requests": len(products), "complete_products": sum(r["business_complete"] for r in products),
               "partial_products": sum(r["status"] == "partial" for r in products),
               "transport_errors": sum(not r["transport_ok"] and not r.get("route_reachable") for r in records),
               "preflight_failures": sum(r["kind"] == "preflight" and not r["route_reachable"] for r in records),
               "response_errors": sum(r["status"] in {"invalid_json", "invalid_contract", "client_error"} for r in records),
               "semantic_failures": sum(any(v is False for v in r.get("semantic_checks", {}).values()) for r in records),
               "response_bytes": sum(r["response_bytes"] for r in records),
               "observations": [{"symbol": r["symbol"], "phase": r["phase"], "status": r["status"],
                                 "complete": r["business_complete"], "elapsed_ms": r["elapsed_ms"],
                                 "response_bytes": r["response_bytes"], "cache": r.get("summary", {}).get("cache"),
                                 "usage": r.get("summary", {}).get("usage")}
                                for r in products]}
    report = {"schema_version": "product-analysis-validation-v1", "mode": mode, "started_at": started, "finished_at": utc_now(),
              "base_url": args.base_url.rstrip("/"), "symbols": symbols, "phases": phases, "focus": args.focus,
              "sections": sections, "after_seconds": args.after_seconds, "auth": {"configured": bool(token), "source": token_source},
              "preflight_only": args.preflight_only,
              "planned_observations": [{"symbol": symbol, "phase": f"{args.after_seconds:g}s_after" if phase == "after" else phase,
                                        "status": "not_tested", "reason": "preflight_only"}
                                       for phase in phases for symbol in symbols] if args.preflight_only else [],
              "limitations": ["Cold labels are observations; existing server caches are not cleared.",
                              "Response bytes measure the received decoded HTTP body, excluding headers/compression overhead.",
                              "Internal HTTP usage is not actual provider request or model-token usage.",
                              "HTTP 200 partial/unsupported/unavailable is not a complete research result.",
                              "Raw responses are retained locally; active credentials are redacted if echoed."],
              "summary": summary, "records": records}
    write_report(args.output, report)
    print(json.dumps(summary, ensure_ascii=False, allow_nan=False))
    return 1 if any(summary[key] for key in ("transport_errors", "semantic_failures", "preflight_failures", "response_errors")) else 0


if __name__ == "__main__":
    raise SystemExit(main())
