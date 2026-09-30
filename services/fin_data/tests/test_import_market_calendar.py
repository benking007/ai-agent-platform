"""交易日历导入：分年取数、完整性、幂等写入与 dry-run 隔离。"""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any
from unittest.mock import Mock

import pandas as pd
import pytest

from scripts import import_market_calendar as importer


def calendar_frame(year: int) -> pd.DataFrame:
    """构造完整自然年，包含开市和休市记录。"""
    day = date(year, 1, 1)
    days = (date(year, 12, 31) - day).days + 1
    dates = [day + timedelta(days=offset) for offset in range(days)]
    return pd.DataFrame(
        {
            "cal_date": [item.strftime("%Y%m%d") for item in dates],
            "is_open": [int(item.weekday() < 5) for item in dates],
            "pretrade_date": [""] * days,
        }
    )


def fake_fetch(_api: str, **params: str) -> pd.DataFrame:
    return calendar_frame(int(params["start_date"][:4]))


class FakeConnection:
    """用字典模拟唯一键与事务，并校验实际 MySQL SQL 语义。"""

    def __init__(self) -> None:
        self.rows: dict[tuple[str, date], tuple[int, str | None]] = {
            ("SH", date(2024, 1, 1)): (0, "保留"),
            ("SZ", date(2024, 1, 1)): (0, None),
        }
        self.pending = self.rows.copy()
        self.selected: tuple[str, date, date] | None = None
        self.commits = 0
        self.rollbacks = 0
        self.fail_write = False

    def cursor(self) -> FakeConnection:
        self.pending = self.rows.copy()
        return self

    def execute(self, sql: str, params: tuple[str, date, date]) -> None:
        assert "SELECT COUNT(*) AS existing_count FROM core_trade_calendar" in sql
        assert "WHERE market=%s AND trade_date BETWEEN %s AND %s" in sql
        assert params[0] in {"US", "HK", "BJ"}
        self.selected = params

    def fetchone(self) -> dict[str, int]:
        assert self.selected is not None
        market, first, last = self.selected
        return {
            "existing_count": sum(
                name == market and first <= day <= last for name, day in self.rows
            )
        }

    def executemany(self, sql: str, rows: list[importer.CalendarRow]) -> None:
        assert " ".join(sql.split()) == (
            "INSERT INTO core_trade_calendar "
            "(market, trade_date, is_trade_day, holiday_name) "
            "VALUES (%s, %s, %s, %s) "
            "ON DUPLICATE KEY UPDATE is_trade_day=VALUES(is_trade_day)"
        )
        for market, day, flag, holiday in rows:
            assert market in {"US", "HK", "BJ"}
            assert type(day) is date
            assert type(flag) is int and flag in (0, 1)
            assert holiday is None
            previous = self.pending.get((market, day))
            self.pending[(market, day)] = (flag, previous[1] if previous else None)
        if self.fail_write:
            raise OSError("模拟批量写入失败")

    def commit(self) -> None:
        self.rows = self.pending.copy()
        self.commits += 1

    def rollback(self) -> None:
        self.pending = self.rows.copy()
        self.rollbacks += 1

    def close(self) -> None:
        pass


def test_yearly_shards_and_dry_run_never_connect(
    capsys: pytest.CaptureFixture[str],
) -> None:
    fetch = Mock(side_effect=fake_fetch)
    connect = Mock(side_effect=AssertionError("dry-run 不应连接数据库"))
    assert importer.import_calendars(
        from_year=2023,
        to_year=2024,
        dry_run=True,
        fetch=fetch,
        connection_factory=connect,
    )
    expected = []
    for market, api in (
        ("US", "us_tradecal"),
        ("HK", "hk_tradecal"),
        ("BJ", "trade_cal"),
    ):
        for year in (2023, 2024):
            params = {"start_date": f"{year}0101", "end_date": f"{year}1231"}
            if market == "BJ":
                params["exchange"] = "SSE"
            expected.append(((api,), params))
    assert fetch.call_args_list == expected
    connect.assert_not_called()
    output = capsys.readouterr().out
    assert "US 2024：将写入 366 行，开市 262 天" in output
    assert output.count("总计 731 行") == 3


def test_mapping_and_idempotent_rerun_preserve_other_markets(
    capsys: pytest.CaptureFixture[str],
) -> None:
    conn = FakeConnection()
    original = conn.rows.copy()
    options: dict[str, Any] = {
        "from_year": 2024,
        "to_year": 2024,
        "fetch": fake_fetch,
        "connection_factory": lambda: conn,
    }
    assert importer.import_calendars(**options)
    assert conn.commits == 3
    assert len(conn.rows) == 3 * 366 + 2
    assert conn.rows[("US", date(2024, 1, 1))] == (1, None)
    assert conn.rows[("US", date(2024, 1, 6))] == (0, None)
    assert "插入 366 行，更新 0 行，总计 366 行" in capsys.readouterr().out
    conn.rows[("HK", date(2024, 1, 1))] = (0, "已有节日")
    assert importer.import_calendars(**options)
    assert len(conn.rows) == 3 * 366 + 2
    assert conn.commits == 6
    assert conn.rows[("HK", date(2024, 1, 1))] == (1, "已有节日")
    assert all(conn.rows[key] == value for key, value in original.items())
    assert capsys.readouterr().out.count("插入 0 行，更新 366 行") == 3


@pytest.mark.parametrize("empty", [False, True])
def test_incomplete_year_is_reported_and_never_written(
    empty: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    frame = calendar_frame(2024).iloc[: 0 if empty else -1]
    connect = Mock()
    for dry_run in (True, False):
        assert not importer.import_calendars(
            "HK",
            2024,
            2024,
            dry_run=dry_run,
            fetch=lambda *_args, **_kwargs: frame,
            connection_factory=connect,
        )
    connect.assert_not_called()
    assert "全自然日日历不完整" in capsys.readouterr().err


@pytest.mark.parametrize("bad", ["duplicate", "outside", "flag", "date", "column"])
def test_reject_invalid_upstream(bad: str) -> None:
    frame = calendar_frame(2024)
    if bad == "duplicate":
        frame.loc[1, "cal_date"] = frame.loc[0, "cal_date"]
    elif bad == "outside":
        frame.loc[0, "cal_date"] = "20230101"
    elif bad == "flag":
        frame.loc[0, "is_open"] = 2
    elif bad == "date":
        frame.loc[0, "cal_date"] = "20240230"
    else:
        frame = frame.drop(columns=["is_open"])
    with pytest.raises(ValueError):
        importer.fetch_year("US", 2024, lambda *_args, **_kwargs: frame)


def test_failed_year_rolls_back(capsys: pytest.CaptureFixture[str]) -> None:
    conn = FakeConnection()
    original = conn.rows.copy()
    conn.fail_write = True
    assert not importer.import_calendars(
        "BJ", 2024, 2024, fetch=fake_fetch, connection_factory=lambda: conn
    )
    assert conn.rows == original
    assert conn.rollbacks == 1
    assert conn.commits == 0
    assert "数据库写入失败" in capsys.readouterr().err


def test_cli_defaults_and_invalid_range(monkeypatch: pytest.MonkeyPatch) -> None:
    run = Mock(return_value=True)
    monkeypatch.setattr(importer, "import_calendars", run)
    assert importer.main(["--dry-run"]) == 0
    run.assert_called_once_with(
        market="all", from_year=2010, to_year=2027, dry_run=True
    )
    with pytest.raises(SystemExit) as exc:
        importer.main(["--from-year", "2027", "--to-year", "2026", "--dry-run"])
    assert exc.value.code == 2
    run.return_value = False
    assert importer.main(["--dry-run"]) == 1
