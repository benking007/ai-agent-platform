"""query_api CLI 输出结构简单测试。"""
import json
import sys
from io import StringIO

import pytest


def test_cli_dates_output_structure():
    """cli_dates 输出为合法 JSON，且包含 dates、count。"""
    from query_api import cli_dates
    buf = StringIO()
    old_stdout = sys.stdout
    try:
        sys.stdout = buf
        cli_dates()
        data = json.loads(buf.getvalue())
        assert "dates" in data and "count" in data
        assert isinstance(data["dates"], list)
    finally:
        sys.stdout = old_stdout


def test_cli_list_output_structure():
    """cli_list 输出为合法 JSON，且包含 date、count、items。"""
    from query_api import cli_list
    buf = StringIO()
    old_stdout = sys.stdout
    try:
        sys.stdout = buf
        cli_list("2026-03-11")
        data = json.loads(buf.getvalue())
        assert "date" in data and "count" in data and "items" in data
        assert data["date"] == "2026-03-11"
    finally:
        sys.stdout = old_stdout
