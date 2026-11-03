"""Offline acceptance-runner checks; no service, provider, or token mutation."""
import base64
import hashlib
import json
import stat

import httpx
import pytest

from scripts import validate_product_analysis as qa


def research(symbol="600570", status="partial"):
    return {"status": status, "subject": {"id": f"CN:{symbol}.SH", "symbol": f"{symbol}.SH", "market": "CN"},
            "snapshot_id": "exact-version", "focus": "overview", "missing_modules": ["specialty"] if status == "partial" else [],
            "modules": {"quote": {"status": "ok", "as_of": "2026-11-03T15:30:00", "version_id": "quote-v1",
                                    "metrics": [{"key": "price", "value": 21.32, "period": None}], "items": [],
                                    "missing": [], "limitations": []}},
            "cache": {"hits": 0, "misses": 1}, "usage": {"internal_http_requests": 2, "llm_calls": 0}}


def fake_client(monkeypatch, handler):
    original = httpx.Client
    monkeypatch.setattr(qa.httpx, "Client", lambda **kwargs: original(transport=httpx.MockTransport(handler)))
    monkeypatch.setenv("FIN_DATA_TOKEN", "test-secret-token")


def test_cli_default_five_symbols_cold_warm_records_partial_without_calling_other_routes(tmp_path, monkeypatch, capsys):
    requests = []

    def handler(request):
        requests.append(request)
        assert request.method == "GET"
        assert request.headers["X-Fin-Data-Token"] == "test-secret-token"
        if request.url.path == qa.API + "/monitor":
            return httpx.Response(200, json={"status": "partial", "counts": {"requests": len(requests)}})
        if request.url.path == qa.API + "/section":
            assert request.url.params["snapshot_id"] == "exact-version"
            return httpx.Response(200, json={"status": "partial", "snapshot_id": "exact-version", "section": "valuation",
                                            "total": 1, "offset": 0, "next_offset": None, "modules": {},
                                            "data": {"status": "partial", "as_of": None, "metrics": [], "items": [],
                                                     "missing": ["forecast_observation_time"]}})
        assert request.url.path == qa.API
        symbol = request.url.params["query"]
        body = research(symbol)
        body["subject"]["symbol"] = symbol if "." in symbol or symbol == "AAPL" else symbol + ".SH"
        return httpx.Response(200, json=body)

    fake_client(monkeypatch, handler)
    output = tmp_path / "audit.json"
    assert qa.main(["--base-url", "http://service.test", "--output", str(output)]) == 0
    report = json.loads(output.read_text())
    summary = json.loads(capsys.readouterr().out)
    assert report["symbols"] == list(qa.DEFAULT_SYMBOLS)
    assert report["phases"] == ["cold", "warm"]
    assert report["mode"] == summary["mode"] == "mock_http"
    assert summary["product_requests"] == summary["partial_products"] == 10
    assert summary["complete_products"] == summary["transport_errors"] == 0
    assert all(not row["business_complete"] for row in report["records"] if row["kind"] == "product")
    assert report["records"][1]["summary"]["modules"]["quote"]["metrics_count"] == 1
    assert not any(word in request.url.path for request in requests for word in ("refresh", "collect", "interpret", "admin"))
    assert "test-secret-token" not in output.read_text()
    assert stat.S_IMODE(output.stat().st_mode) == 0o600


def test_opt_in_after_phase_waits_once_and_records_real_body_bytes():
    waits, bodies = [], []

    def handler(request):
        body = {"status": "ok", "counts": {}} if request.url.path.endswith("monitor") else research("002155")
        response = httpx.Response(200, json=body)
        bodies.append(response.content)
        return response

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        runner = qa.Runner(client, base_url="http://service.test", sleep=waits.append)
        records = runner.run(symbols=["002155"], phases=["cold", "warm", "after"], sections=[], after_seconds=16)
    assert waits == [16]
    products = [row for row in records if row["kind"] == "product"]
    assert [row["phase"] for row in products] == ["cold", "warm", "16s_after"]
    assert [row["response_bytes"] for row in records] == [len(body) for body in bodies]
    for row, raw in zip(records, bodies):
        assert base64.b64decode(row["raw_body_base64"]) == raw
        assert row["response_sha256"] == hashlib.sha256(raw).hexdigest()


def test_preflight_connection_refused_records_actionable_failure_and_all_cases_untested(tmp_path, monkeypatch, capsys):
    calls = []

    def handler(request):
        calls.append(request)
        raise httpx.ConnectError("connection refused token=test-secret-token", request=request)

    fake_client(monkeypatch, handler)
    output = tmp_path / "blocked.json"
    assert qa.main(["--preflight-only", "--after-seconds", "16", "--timeout", "1", "--output", str(output)]) == 1
    report = json.loads(output.read_text())
    assert len(calls) == 3
    assert report["summary"]["preflight_failures"] == 3
    assert report["mode"] == "mock_preflight"
    assert report["summary"]["product_requests"] == 0
    assert len(report["planned_observations"]) == 15
    assert all(row["status"] == "not_tested" for row in report["planned_observations"])
    assert all(row["status"] == "network_error" and row["action"] for row in report["records"])
    assert all(row["error"] == "connection_refused" for row in report["records"])
    assert "test-secret-token" not in output.read_text() + capsys.readouterr().out


def test_preflight_route_validation_checks_do_not_load_product_data(tmp_path, monkeypatch):
    queries = []

    def handler(request):
        queries.append(str(request.url))
        assert not request.url.params
        return httpx.Response(200, json={"status": "no_data"}) if request.url.path.endswith("monitor") else httpx.Response(
            422, json={"detail": "required query parameter missing"})

    fake_client(monkeypatch, handler)
    output = tmp_path / "preflight.json"
    assert qa.main(["--preflight-only", "--output", str(output)]) == 0
    report = json.loads(output.read_text())
    assert report["summary"]["preflight_failures"] == 0
    assert report["summary"]["transport_errors"] == 0
    assert all(row["route_reachable"] for row in report["records"])
    assert len(queries) == 3


def test_cli_can_run_only_one_symbol_one_phase_without_sections(tmp_path, monkeypatch):
    products = []

    def handler(request):
        if request.url.path.endswith("monitor"):
            return httpx.Response(200, json={"status": "no_data"})
        assert request.url.path == qa.API
        products.append(dict(request.url.params))
        return httpx.Response(200, json=research("600036"))

    fake_client(monkeypatch, handler)
    output = tmp_path / "one-symbol.json"
    assert qa.main(["--symbol", "600036", "--phases", "warm", "--sections", "", "--output", str(output)]) == 0
    report = json.loads(output.read_text())
    assert report["symbols"] == ["600036"] and report["phases"] == ["warm"]
    assert products == [{"query": "600036", "focus": "overview"}]
    assert report["summary"]["product_requests"] == 1


def test_timeout_and_http_error_are_kept_without_secret_exception_text():
    def handler(request):
        if request.url.path.endswith("monitor"):
            raise httpx.ReadTimeout("token=secret", request=request)
        return httpx.Response(403, json={"detail": "authentication required"})

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        runner = qa.Runner(client, base_url="http://service.test", token="secret")
        timeout = runner.request("monitor", qa.API + "/monitor", phase="before")
        denied = runner.request("product", qa.API, phase="cold", params={"query": "600570"})
    assert timeout["status"] == "timeout" and not timeout["transport_ok"]
    assert denied["status"] == "http_error" and denied["http_status"] == 403
    assert "FIN_DATA_TOKEN" in denied["action"]
    assert "token=secret" not in json.dumps([timeout, denied])


def test_raw_local_audit_redacts_credentials_if_server_echoes_them():
    payload = {"status": "error", "message": "echo:active-secret", "access_token": "other-secret"}
    with httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, json=payload))) as client:
        record = qa.Runner(client, base_url="http://service.test", token="active-secret").request(
            "product", qa.API, phase="cold", params={"query": "600570"})
    decoded = base64.b64decode(record["raw_body_base64"]).decode()
    assert record["raw_body_redacted"] is True
    assert "active-secret" not in json.dumps(record) + decoded
    assert "other-secret" not in json.dumps(record) + decoded


def test_auth_precedence_and_missing_file_do_not_create_credentials(tmp_path, monkeypatch):
    token_file = tmp_path / "token"
    token_file.write_text("file-secret\n")
    monkeypatch.setenv("FIN_DATA_TOKEN", " 'env-secret' ")
    assert qa.load_token(token_file) == ("env-secret", "environment")
    monkeypatch.delenv("FIN_DATA_TOKEN")
    assert qa.load_token(token_file) == ("file-secret", "file")
    missing = tmp_path / "does-not-exist" / "token"
    monkeypatch.setenv("FIN_DATA_TOKEN_FILE", str(missing))
    assert qa.load_token() == ("", "none")
    assert not missing.parent.exists()


def test_runner_refuses_non_read_only_paths_and_overall_budget_exhaustion():
    with httpx.Client(transport=httpx.MockTransport(lambda _: pytest.fail("No HTTP expected"))) as client:
        runner = qa.Runner(client, base_url="http://service.test")
        with pytest.raises(ValueError, match="read-only"):
            runner.request("refresh", qa.API + "/refresh", phase="cold")
        runner.deadline = 0
        record = runner.request("product", qa.API, phase="cold", params={"query": "600570"})
    assert record["status"] == "not_tested"
    assert record["error"] == "overall_time_budget_exhausted"


@pytest.mark.parametrize("options", [
    ["--after-seconds", "61"], ["--after-seconds", "nan"], ["--timeout", "0"],
    ["--max-seconds", "0"], ["--phases", "after"], ["--sections", "refresh"],
    ["--base-url", "http://user:password@service.test"], ["--base-url", "http://service.test?token=secret"],
])
def test_invalid_cli_configuration_is_rejected_before_network(tmp_path, options):
    with pytest.raises(SystemExit) as exc:
        qa.main(["--output", str(tmp_path / "never.json"), *options])
    assert exc.value.code == 2


def test_semantics_do_not_claim_partial_empty_or_missing_facts_complete():
    assert not qa.business_complete(research(status="partial"))
    assert qa.business_complete(research(status="ok"))
    assert not qa.business_complete({"status": "ok", "modules": {}})
    broken = research(status="ok")
    broken["ready"] = True
    broken["missing_modules"] = ["fundamentals"]
    broken["modules"]["valuation"] = {"status": "ok", "metrics": [{"key": "forward_pe_2027", "value": 10}], "items": []}
    checks = qa.semantic_checks(broken, "600570")
    assert checks["no_ready_claim_with_missing_modules"] is False
    assert checks["valuation_forward_pe_2027_dated_basis"] is False


@pytest.mark.parametrize("message,reason", [("Operation not permitted", "network_restricted"),
                                           ("Network is unreachable", "network_unreachable"),
                                           ("TLS connection failed", "connection_failed")])
def test_network_failure_classification_is_safe_and_actionable(message, reason):
    assert qa.network_reason(httpx.ConnectError(message)) == reason
