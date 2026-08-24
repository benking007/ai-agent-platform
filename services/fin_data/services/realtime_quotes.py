#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
实时行情（指数 & 个股）查询：
- 直接向腾讯行情接口 qt.gtimg.cn 拉取最新报价，不落地到本地数据库。
- 统一封装为 JSON 结构，供 FastAPI 路由 `/api/v1/realtime/quotes` 使用。
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import requests

BEIJING_TZ = timezone(timedelta(hours=8))

# 默认的大盘指数列表（用户未指定 symbols 时使用）
DEFAULT_INDEX_SYMBOLS: List[str] = [
    "sh000001",  # 上证指数
    "sz399001",  # 深证成指
    "sz399006",  # 创业板指
    "sh000016",  # 上证50
    "sh000300",  # 沪深300
    "sh000905",  # 中证500
    "sh000985",  # 中证全指
]


@dataclass
class QuoteItem:
    symbol: str
    code: str
    name: str
    last: float
    prev_close: float
    open: float
    high: float
    low: float
    change: float
    change_percent: float
    volume: int
    time: str
    raw_type: str
    amount: float = 0.0  # 成交额（万元，fields[37]；短格式为 0）

    def to_dict(self) -> Dict[str, Any]:
        return {
            "symbol": self.symbol,
            "code": self.code,
            "name": self.name,
            "last": self.last,
            "prev_close": self.prev_close,
            "open": self.open,
            "high": self.high,
            "low": self.low,
            "change": self.change,
            "change_percent": self.change_percent,
            "volume": self.volume,
            "time": self.time,
            "raw_type": self.raw_type,
            "amount": self.amount,
        }


def _parse_float(value: str) -> float:
    try:
        return float(value)
    except Exception:
        return 0.0


def _parse_int(value: str) -> int:
    try:
        return int(float(value))
    except Exception:
        return 0


def _parse_time_str(ts_str: str) -> str:
    """
    将腾讯返回的时间字段（YYYYMMDDhhmmss）转换为 ISO8601（北京时间）。
    若格式不合法则返回空字符串。
    """
    s = (ts_str or "").strip()
    if len(s) != 14 or not s.isdigit():
        return ""
    try:
        dt = datetime(
            year=int(s[0:4]),
            month=int(s[4:6]),
            day=int(s[6:8]),
            hour=int(s[8:10]),
            minute=int(s[10:12]),
            second=int(s[12:14]),
            tzinfo=BEIJING_TZ,
        )
        return dt.isoformat()
    except Exception:
        return ""


def _detect_raw_type(symbol: str) -> str:
    """
    粗略区分指数 / 个股。
    当前实现：在默认指数列表中的视为 index，其余视为 stock。
    """
    return "index" if symbol in DEFAULT_INDEX_SYMBOLS else "stock"


def fetch_realtime_quotes(symbols: Optional[List[str]] = None, timeout: float = 3.0) -> Dict[str, Any]:
    """
    调用腾讯 qt.gtimg.cn 实时行情接口，返回统一 JSON 结构。

    :param symbols: 代码列表，如 ["sh000001", "sz399001", "sh600570"]。
                    为空时使用 DEFAULT_INDEX_SYMBOLS。
    :param timeout: HTTP 超时时间（秒）。
    """
    from time import time

    sym_list = [s.strip() for s in (symbols or []) if s and s.strip()]
    if not sym_list:
        sym_list = DEFAULT_INDEX_SYMBOLS.copy()

    ts_ms = int(time() * 1000)
    url = f"https://qt.gtimg.cn/q={','.join(sym_list)}&_={ts_ms}"

    resp = requests.get(url, timeout=timeout)
    resp.raise_for_status()

    text = resp.text or ""
    items: List[QuoteItem] = []

    for line in text.splitlines():
        line = line.strip()
        if not line or not line.startswith("v_"):
            continue
        # 形如：v_sh000001="1~上证指数~000001~...~";
        try:
            var_part, data_part = line.split("=", 1)
        except ValueError:
            continue

        var_part = var_part.strip()
        if not var_part.startswith("v_"):
            continue
        symbol = var_part[2:]

        data_part = data_part.strip().rstrip(";").strip()
        if data_part.startswith('"') and data_part.endswith('"'):
            data_part = data_part[1:-1]
        if not data_part:
            continue

        fields = data_part.split("~")
        # A/美股标准盘口 ≥35 段；外汇(310) 等短报价 ≥4 段（第 4 段=现价）
        if len(fields) < 4:
            continue

        name = fields[1]
        code = fields[2]
        last = _parse_float(fields[3])
        if len(fields) >= 35:
            prev_close = _parse_float(fields[4])
            open_price = _parse_float(fields[5])
            volume = _parse_int(fields[6])
            high = _parse_float(fields[33])
            low = _parse_float(fields[34])
            change = _parse_float(fields[31])
            change_percent = _parse_float(fields[32])
            time_str = _parse_time_str(fields[30])
        else:
            # 外汇短格式（已验证 whUSDCNY）：
            # 310~名称~代码~现价~0~YYYYMMDDhhmmss~...~涨跌额(12)~涨跌幅%(13)~...
            # 更短行回退：倒数第 2=涨跌额，倒数第 1=涨跌幅
            prev_close = _parse_float(fields[4]) if len(fields) > 4 else 0.0
            open_price = _parse_float(fields[6]) if len(fields) > 6 else 0.0
            volume = 0
            high = _parse_float(fields[7]) if len(fields) > 7 else 0.0
            low = _parse_float(fields[8]) if len(fields) > 8 else 0.0
            if len(fields) >= 14:
                change = _parse_float(fields[12])
                change_percent = _parse_float(fields[13])
            else:
                change = _parse_float(fields[-2]) if len(fields) >= 6 else 0.0
                change_percent = _parse_float(fields[-1]) if len(fields) >= 5 else 0.0
            time_str = _parse_time_str(fields[5]) if len(fields) > 5 else ""

        item = QuoteItem(
            symbol=symbol,
            code=code,
            name=name,
            last=last,
            prev_close=prev_close,
            open=open_price,
            high=high,
            low=low,
            change=change,
            change_percent=change_percent,
            volume=volume,
            time=time_str,
            raw_type=_detect_raw_type(symbol),
            amount=_parse_float(fields[37]) if len(fields) > 37 else 0.0,
        )
        items.append(item)

    fetched_at = datetime.now(BEIJING_TZ).isoformat()
    return {
        "source": "qt.gtimg.cn",
        "fetched_at": fetched_at,
        "count": len(items),
        "items": [it.to_dict() for it in items],
    }


__all__ = ["fetch_realtime_quotes", "DEFAULT_INDEX_SYMBOLS"]

