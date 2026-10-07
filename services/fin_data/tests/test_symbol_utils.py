# -*- coding: utf-8 -*-
"""symbol 归一单元测试（不连库）。"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from core.symbol_utils import parse_symbol, parse_ts_code, to_symbol, SymbolError


def test_a_share_sh_sz_bj():
    assert to_symbol("600000", "SH") == "600000.SH"
    assert to_symbol("000001", "SZ") == "000001.SZ"
    assert to_symbol("830001", "BJ") == "830001.BJ"
    assert to_symbol("430047") == "430047.BJ"
    assert to_symbol("688001") == "688001.SH"
    assert to_symbol("300001") == "300001.SZ"


def test_ts_code_passthrough():
    assert to_symbol("600000.SH") == "600000.SH"
    assert to_symbol("000001.SZ") == "000001.SZ"
    assert parse_ts_code("00700.HK")["symbol"] == "00700.HK"
    assert parse_ts_code("AAPL")["symbol"] == "AAPL.US"
    assert parse_ts_code("AAPL.US")["symbol"] == "AAPL.US"


def test_hk_zero_pad():
    assert to_symbol("700", "HK") == "00700.HK"
    assert to_symbol("00700", "HK") == "00700.HK"
    assert to_symbol("9988.HK") == "09988.HK"


def test_us_and_exchange_alias():
    assert to_symbol("AAPL", "US") == "AAPL.US"
    assert to_symbol("aapl", "nasdaq") == "AAPL.US"
    p = parse_symbol("600000", "SSE")
    assert p["market"] == "SH" and p["symbol"] == "600000.SH"


def test_parse_fields():
    p = parse_symbol("00700.HK")
    assert p["code"] == "00700"
    assert p["market"] == "HK"
    assert p["suffix"] == "HK"


def test_shenwan_index_suffix():
    p = parse_symbol("801010.SI")
    assert p["code"] == "801010"
    assert p["market"] == "SI"
    assert p["suffix"] == "SI"
    assert p["symbol"] == "801010.SI"
    assert to_symbol("801080.SI") == "801080.SI"


def test_invalid():
    try:
        to_symbol("", None)
        assert False, "should raise"
    except SymbolError:
        pass
