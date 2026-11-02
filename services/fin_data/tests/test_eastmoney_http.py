"""Eastmoney responses must be inflated before JSON parse.

urllib does not decompress. A gzip body (header or magic) used to fail bank
F10 warm-up for 600926, 601077, 601658, 601860, and 601939.
"""

from __future__ import annotations

import gzip
import json
import sys
import types
import zlib

import pytest

from clients import eastmoney_bank_indicator as bank
from clients import eastmoney_feeder_holdings as feeder
from clients.eastmoney_http import decode_http_body, get_json


_BANK_PAYLOAD = {
    "data": [{
        "SECUCODE": "601939.SH",
        "SECURITY_NAME_ABBR": "建设银行",
        "ORG_TYPE": "银行",
        "REPORT_DATE": "2026-09-30 00:00:00",
        "NOTICE_DATE": "2026-10-30 00:00:00",
        "REPORT_DATE_NAME": "2026三季报",
        "NET_INTEREST_MARGIN": 1.31,
        "NONPERLOAN": 1.35,
        "BLDKBBL": 240.0,
        "HXYJBCZL": 14.1,
    }]
}


class _Body:
    def __init__(self, raw: bytes, encoding: str | None):
        self._raw = raw
        self.headers = {} if encoding is None else {"Content-Encoding": encoding}

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def _opener(raw: bytes, encoding: str | None, seen: dict):
    def opener(request, timeout=12):
        seen["accept"] = request.get_header("Accept-encoding")
        seen["timeout"] = timeout
        return _Body(raw, encoding)

    return opener


def test_plain_json_is_unchanged():
    raw = b'{"ok":true}'
    assert decode_http_body(raw, None) == raw
    assert decode_http_body(raw, "identity") == raw
    assert decode_http_body(raw, "gzip") == raw


def test_gzip_header_deflate_and_magic_are_inflated():
    payload = b'{"nim":1.31}'
    assert decode_http_body(gzip.compress(payload), "gzip") == payload
    assert decode_http_body(gzip.compress(payload), "x-gzip") == payload
    assert decode_http_body(gzip.compress(payload), "identity") == payload
    assert decode_http_body(gzip.compress(payload), None) == payload
    assert decode_http_body(zlib.compress(payload), "deflate") == payload
    compressor = zlib.compressobj(wbits=-zlib.MAX_WBITS)
    raw_deflate = compressor.compress(payload) + compressor.flush()
    assert decode_http_body(raw_deflate, "deflate") == payload


def test_brotli_uses_decoder_when_present_and_errors_when_absent(monkeypatch):
    module = types.ModuleType("brotli")
    module.decompress = lambda raw: b'{"br":1}'
    monkeypatch.setitem(sys.modules, "brotli", module)
    assert decode_http_body(b"\x01\x02", "br") == b'{"br":1}'

    real_import = __import__("importlib").import_module

    def guarded(name, *args, **kwargs):
        if name in {"brotli", "brotlicffi"}:
            raise ImportError(name)
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr("clients.eastmoney_http.importlib.import_module", guarded)
    with pytest.raises(OSError, match="brotli"):
        decode_http_body(b"\x01", "br")


def test_bank_f10_gzip_fixture_parses_disclosed_metrics():
    """The five failed bank codes returned gzip; 601939 stands in for that set."""
    bank.clear_cache()
    raw = gzip.compress(json.dumps(_BANK_PAYLOAD).encode("utf-8"))
    seen: dict = {}
    rows = bank.fetch_bank_indicator(
        "601939",
        opener=_opener(raw, "gzip", seen),
        use_cache=False,
    )
    assert seen["accept"] and "gzip" in seen["accept"]
    assert seen["timeout"] == 12
    assert rows[0]["ts_code"] == "601939.SH"
    assert rows[0]["nim"] == 1.31
    assert rows[0]["npl_ratio"] == 1.35
    assert rows[0]["provision_coverage"] == 240.0
    assert rows[0]["cet1"] == 14.1
    with pytest.raises(UnicodeDecodeError):
        raw.decode("utf-8")


def test_bank_f10_gzip_magic_without_header_still_parses():
    bank.clear_cache()
    raw = gzip.compress(json.dumps(_BANK_PAYLOAD).encode("utf-8"))
    rows = bank.fetch_bank_indicator(
        "600926",
        opener=_opener(raw, None, {}),
        use_cache=False,
    )
    assert rows[0]["name"] == "建设银行"
    assert rows[0]["nim"] == 1.31


def test_feeder_http_json_gunzips():
    raw = gzip.compress(json.dumps({"Datas": {"ETFCODE": "518880"}}).encode("utf-8"))
    payload = feeder._http_json(
        "https://fundmobapi.eastmoney.com/example",
        opener=_opener(raw, "gzip", {}),
    )
    assert payload["Datas"]["ETFCODE"] == "518880"


def test_get_json_rejects_unknown_encoding():
    with pytest.raises(OSError, match="unsupported Content-Encoding"):
        get_json(
            "https://emweb.securities.eastmoney.com/example",
            opener=_opener(b"not-json", "zstd", {}),
        )
