"""Direct stock contracts from byte-exact anonymous fixtures and explicit negative cases."""
from copy import deepcopy
from datetime import datetime
import json

import httpx
import pytest

from core.db_connection import get_connection
from kaipanla.client import Client, Response
from kaipanla.parsers import SourceError, parse
from kaipanla.registry import request_params, validate_scope
from kaipanla.service import Service, TZ, configured_scopes
from kaipanla.store import Store
from tests.test_kaipanla import fixture

DAY = "2026-11-03"
NOW = 1793684766.963008
PROFILE = fixture("stock_profile_600570")
PLATES = fixture("stock_plates_600570")


@pytest.fixture
def store(tmp_path, monkeypatch):
    monkeypatch.setenv("KAIPANLA_ENABLED", "1")
    return Store(lambda: get_connection(str(tmp_path / "direct.sqlite")))


class ObservedClient:
    def __init__(self, payload):
        self.payload, self.calls = payload, []

    def fetch(self, dataset, params):
        self.calls.append((dataset, dict(params)))
        return Response(json.dumps(self.payload).encode(), 200, NOW, 5)


def test_direct_methods_use_only_reviewed_anonymous_parameters():
    profile = request_params("stock_profile", "600570", DAY)
    assert profile == {"a":"GetStockPanKou", "c":"StockL2Data", "PhoneOSNew":"1",
                       "VerSion":"5.20.0.2", "apiv":"w41", "StockID":"600570"}
    plates = request_params("stock_plates", "600570", DAY)
    assert plates == {"a":"GetStockIDPlate", "c":"StockL2Data", "PhoneOSNew":"1",
                      "VerSion":"5.22.0.2", "apiv":"w43", "StockID":"600570", "Type":"2"}
    assert "Date" not in plates and "Time" not in plates
    with pytest.raises(ValueError, match="date_required"):
        request_params("stock_profile", "600570", None)
    assert not any(dataset in {"stock_profile", "stock_plates"} for dataset, _ in configured_scopes())


@pytest.mark.parametrize("dataset", ["stock_profile", "stock_plates"])
@pytest.mark.parametrize("symbol", ["00700.HK", "AAPL", "600570&Token=x", "12345"])
def test_direct_stock_scope_rejects_other_market_forms_and_injection(dataset, symbol):
    with pytest.raises(ValueError, match="invalid_scope"):
        validate_scope(dataset, symbol)


def test_profile_preserves_public_key_names_without_guessing_pe_definition_or_units():
    result = parse("stock_profile", PROFILE, DAY)
    row = result["items"][0]
    assert row["symbol"] == "600570" and row["name"] == "恒生电子"
    assert row["last_px"] == 21.17 and row["high_px"] == 21.72 and row["low_px"] == 20.89
    assert row["open_px"] == 21.34 and row["TTMPeRate"] == 29.71 and row["jtPeRate"] == 32.61
    assert row["pe_rate"] == 52.3 and row["dyn_pb_rate"] == 3.99
    assert row["metrics"]["pe_rate"] == 52.3
    assert "dynamic_pe" not in row["metrics"] and "static_pe" not in row["metrics"]
    assert all(field["label"] == field["key"] and field["unit"] is None for field in result["field_schema"])
    assert result["raw_payload"] == PROFILE and row["raw_row"] == PROFILE
    assert result["data_date"] == DAY and result["is_complete"] is None
    assert result["semantic_status"] == "partial" and result["universe_complete"] is None


def test_profile_requires_requested_day_and_valid_response_identity():
    with pytest.raises(SourceError, match="指定待核验日期"):
        parse("stock_profile", PROFILE)
    for key, value in [("day", None), ("code", "60057"), ("name", "longhuvip.com")]:
        payload = deepcopy(PROFILE); payload[key] = value
        with pytest.raises(SourceError):
            parse("stock_profile", payload, DAY)
    with pytest.raises(SourceError) as exc:
        parse("stock_profile", PROFILE, "2026-11-02")
    assert exc.value.code == "date_mismatch"


@pytest.mark.parametrize("value", ["nonsense", "23%", float("nan"), True, {"value": 1}])
def test_profile_rejects_unusable_numeric_fields(value):
    payload = deepcopy(PROFILE); payload["real"]["last_px"] = value
    with pytest.raises(SourceError) as exc:
        parse("stock_profile", payload, DAY)
    assert exc.value.code == "stock_direct_value_invalid"


def test_profile_missing_metric_is_unknown_not_zero():
    payload = deepcopy(PROFILE); del payload["real"]["TTMPeRate"]
    result = parse("stock_profile", payload, DAY)
    assert result["items"][0]["TTMPeRate"] is None
    assert result["semantic_status"] == "partial"


def test_profile_with_only_empty_metrics_is_not_a_valid_data_hit():
    payload = deepcopy(PROFILE)
    payload["real"] = {key: None for key in payload["real"]}
    with pytest.raises(SourceError) as exc:
        parse("stock_profile", payload, DAY)
    assert exc.value.code == "empty_unverified"


def test_related_plates_have_no_response_identity_date_count_or_completeness():
    result = parse("stock_plates", PLATES, DAY)
    assert len(result["items"]) == 27 and result["items"][0]["plate_id"] == "801112"
    assert result["items"][0]["name"] == "互联网金融" and result["items"][0]["value"] == -1.052
    assert result["items"][0]["source_lists"] == ["ListJX"]
    assert result["data_date"] is None and result["upstream_total"] is None
    assert result["is_complete"] is None and result["universe_complete"] is None
    assert result["semantic_status"] == "partial"
    assert "symbol" not in result["items"][0]  # Only Service can bind reviewed request evidence.
    assert result["raw_payload"] == PLATES


def test_related_plates_deduplicate_identical_rows_but_reject_conflicts():
    payload = deepcopy(PLATES); payload["List"] = [deepcopy(payload["ListJX"][0])]
    result = parse("stock_plates", payload)
    assert len(result["items"]) == 27
    assert result["items"][0]["source_lists"] == ["List", "ListJX"]
    payload["List"][0][2] = 100
    with pytest.raises(SourceError) as exc:
        parse("stock_plates", payload)
    assert exc.value.code == "stock_plate_conflict"


@pytest.mark.parametrize("row", [["601112","错误",1], ["801112","",1], ["801112","名称",None],
                                  ["801112","名称","bad"], ["801112","名称",False], ["801112"]])
def test_related_plate_rows_are_strictly_validated(row):
    payload = deepcopy(PLATES); payload["ListJX"] = [row]
    with pytest.raises(SourceError):
        parse("stock_plates", payload)


def test_empty_or_half_missing_related_plate_response_is_not_claimed_complete():
    for payload in [{"errcode":"0","List":[],"ListJX":[]}, {"errcode":"0","List":[]}]:
        with pytest.raises(SourceError):
            parse("stock_plates", payload)


def test_service_stores_profile_only_under_validated_response_day_and_code(store):
    client = ObservedClient(PROFILE)
    service = Service(store, client)
    result = service.refresh("stock_profile", "600570", DAY)
    assert result["available"] is True and result["semantic_status"] == "partial"
    assert result["scope_binding"] == "response_code" and result["field_mapping"] == "upstream_named_keys"
    assert result["is_complete"] is None and result["universe_complete"] is None
    assert service.read("stock_profile", "600570", DAY)["items"][0]["TTMPeRate"] == 29.71
    assert len(client.calls) == 1
    client.payload = {**PROFILE, "code":"600519"}
    rejected = service.refresh("stock_profile", "600570", DAY)
    assert rejected["available"] is False and rejected["reason_code"] == "scope_mismatch"
    assert service.read("stock_profile", "600570", DAY)["last_error_code"] == "scope_mismatch"
    assert service.read("stock_profile", "600570", DAY)["items"][0]["symbol"] == "600570"
    client.payload = PROFILE
    mismatch = service.refresh("stock_profile", "600570", "2026-11-02")
    assert mismatch["available"] is False and mismatch["reason_code"] == "date_mismatch"
    assert store.snapshot("stock_profile", "600570", "2026-11-02") is None


def test_service_related_plates_bind_request_evidence_without_fabricated_date(store):
    client = ObservedClient(PLATES)
    service = Service(store, client)
    result = service.refresh("stock_plates", "600570", DAY)
    assert result["available"] is True and result["semantic_status"] == "partial"
    assert result["data_date"] is None and result["requested_date"] is None
    assert result["requested_symbol"] == "600570" and result["scope_binding"] == "request_evidence"
    assert result["observed_at"] == datetime.fromtimestamp(NOW, TZ).isoformat()
    assert result["evidence_ids"]
    assert all(row["symbol"] == "600570" and row["symbol_source"] == "request_evidence" for row in result["items"])
    assert "Date" not in client.calls[0][1] and "Time" not in client.calls[0][1]
    assert store.snapshot("stock_plates", "600570", DAY) is None
    assert store.snapshot("stock_plates", "600570", None)["payload"]["data_date"] is None
    assert service.read("stock_plates", "600570", DAY)["data_date"] is None


@pytest.mark.parametrize("dataset", ["stock_profile", "stock_plates"])
def test_direct_transport_remains_anonymous_and_rejects_unreviewed_date_parameters(dataset):
    seen = []
    def handler(request):
        seen.append(request)
        assert "authorization" not in request.headers and "cookie" not in request.headers
        assert not ({"Token","UserID","DeviceID"} & set(request.url.params))
        return httpx.Response(200, json=PROFILE if dataset == "stock_profile" else PLATES)
    client = Client(transport=httpx.MockTransport(handler), pace=0)
    params = request_params(dataset, "600570", DAY)
    assert client.fetch(dataset, params).http_status == 200 and len(seen) == 1
    with pytest.raises(ValueError, match="unreviewed_upstream_request"):
        client.fetch(dataset, {**params,"Date":DAY})
    assert len(seen) == 1
