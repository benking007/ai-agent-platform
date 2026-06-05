"""ASPD mootdx client — 通达信 TCP 7709 行情封装。

mootdx 客户端走通达信 TCP 二进制协议，不是 HTTP，不受东财风控影响。
但 pytdx 的 TCP 连接是 **线程不安全的**——一个 connection 同时只能跑
一个请求，否则会读到对方的响应。本模块用进程级锁 + 单例 client 做串行。

数据源连通性靠首次 client.factory() 自动选最快服务器（mootdx 内置 100+ 个
通达信服务器，本机网络环境下约有 30-40% 可用）。

支持：
  - F10 9 大类文本资料（4-25 KB / 类）
  - 实时盘口 quotes() 五档买卖 + 成交量 + servertime
  - 逐笔成交 transaction()（仅盘中有数据，盘后空）
"""

from __future__ import annotations

import logging
import threading
from typing import Any

from mootdx.quotes import Quotes

log = logging.getLogger("fin-data.aspd.mootdx")

F10_CATEGORIES = (
    "最新提示", "公司概况", "财务分析", "股东研究", "股本结构",
    "资本运作", "业内点评", "行业分析", "公司大事",
)

_lock = threading.Lock()
_client: Quotes | None = None


class MootdxError(RuntimeError):
    """mootdx 调用失败 — TCP 断 / 服务器无响应 / 解析异常。路由层 catch 返回 503。"""


def _get_client() -> Quotes:
    """单例：首次会自动选最快服务器（mootdx 内部），后续复用。"""
    global _client
    if _client is None:
        with _lock:
            if _client is None:
                _client = Quotes.factory(market="std")
    return _client


def f10(code: str, categories: list[str] | None = None) -> dict[str, str]:
    """取 F10 文本资料。

    参数：
        code: 6 位股票代码
        categories: 要拉的分类列表，None = 全部 9 类
                    合法值：F10_CATEGORIES 中的字符串

    返回：{分类: 文本} dict。某类拉不到则跳过（不写键）。
    """
    cats = categories or list(F10_CATEGORIES)
    invalid = [c for c in cats if c not in F10_CATEGORIES]
    if invalid:
        raise MootdxError(f"unknown categories: {invalid}; valid={list(F10_CATEGORIES)}")

    client = _get_client()
    out: dict[str, str] = {}
    with _lock:
        for cat in cats:
            try:
                text = client.F10(symbol=code, name=cat) or ""
            except Exception as e:  # noqa: BLE001 — TCP / pytdx 内部异常都吃掉
                log.warning("mootdx.f10.fail code=%s cat=%s err=%s", code, cat, e)
                continue
            if text:
                out[cat] = text
    if not out:
        raise MootdxError(f"f10 returned empty for {code}: 所有分类都失败 / 该股不存在")
    return out


def quotes_realtime(codes: list[str]) -> list[dict[str, Any]]:
    """实时盘口（五档买卖 + 成交量 + servertime）。

    参数：
        codes: 6 位代码列表，1-50 只
    返回：[{code, price, last_close, open, high, low, vol, amount,
            bid1..bid5, ask1..ask5, bid_vol1..5, ask_vol1..5, servertime}]
    """
    if not codes:
        return []
    if len(codes) > 50:
        raise MootdxError(f"codes 上限 50，给了 {len(codes)}")

    client = _get_client()
    with _lock:
        try:
            df = client.quotes(symbol=codes)
        except Exception as e:  # noqa: BLE001
            raise MootdxError(f"quotes failed: {type(e).__name__}: {e}") from e

    if df is None or len(df) == 0:
        return []

    keep = [
        "code", "price", "last_close", "open", "high", "low",
        "vol", "amount", "cur_vol",
        "bid1", "bid2", "bid3", "bid4", "bid5",
        "ask1", "ask2", "ask3", "ask4", "ask5",
        "bid_vol1", "bid_vol2", "bid_vol3", "bid_vol4", "bid_vol5",
        "ask_vol1", "ask_vol2", "ask_vol3", "ask_vol4", "ask_vol5",
        "servertime",
    ]
    rows: list[dict[str, Any]] = []
    for _, row in df.iterrows():
        item: dict[str, Any] = {}
        for k in keep:
            if k in df.columns:
                v = row[k]
                # pytdx 返回的 servertime 是 str，其它都是 numeric。统一类型友好
                if isinstance(v, (int, float)):
                    item[k] = float(v) if k != "code" else str(v)
                else:
                    item[k] = str(v) if v is not None else None
        rows.append(item)
    return rows


def transaction_recent(code: str, offset: int = 30) -> list[dict[str, Any]]:
    """最近 N 笔逐笔成交。盘后返回空数组（mootdx 限制）。

    参数：
        code: 6 位股票代码
        offset: 最近 N 笔，1-2000
    返回：[{time, price, vol, num, buyorsell}]
    """
    if not (1 <= offset <= 2000):
        raise MootdxError(f"offset 必须 1-2000，给了 {offset}")

    client = _get_client()
    with _lock:
        try:
            df = client.transaction(symbol=code, start=0, offset=offset)
        except Exception as e:  # noqa: BLE001
            raise MootdxError(f"transaction failed: {type(e).__name__}: {e}") from e

    if df is None or len(df) == 0:
        return []

    rows: list[dict[str, Any]] = []
    for _, row in df.iterrows():
        rows.append({
            "time": str(row.get("time", "")),
            "price": float(row.get("price", 0) or 0),
            "vol": int(row.get("vol", 0) or 0),
            "num": int(row.get("num", 0) or 0),
            # buyorsell: 0=buy, 1=sell, 2=neutral
            "buyorsell": int(row.get("buyorsell", 2) or 2),
        })
    return rows
