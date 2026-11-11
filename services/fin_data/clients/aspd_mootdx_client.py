"""ASPD mootdx client — 通达信 TCP 7709 行情封装。

mootdx 客户端走通达信 TCP 二进制协议，不是 HTTP，不受东财风控影响。
但 pytdx 的 TCP 连接是 **线程不安全的**——一个 connection 同时只能跑
一个请求，否则会读到对方的响应。本模块用进程级锁 + 单例 client 做串行。

数据源连通性靠首次 client.factory() 自动选最快服务器（mootdx 内置 100+ 个
通达信服务器，本机网络环境下约有 30-40% 可用）。

支持：
  - F10 9 大类文本资料（4-25 KB / 类）
  - 实时盘口：mootdx quotes() 优先，空/异常时 fallback 到腾讯原始五档字段
  - 逐笔成交 transaction()（仅盘中有数据，盘后空）
"""

from __future__ import annotations

import logging
import os
import threading
import time
from datetime import datetime
from typing import Any, Callable, TypeVar

import requests
from mootdx.quotes import Quotes

from clients.aspd_health import record_fail, record_ok

log = logging.getLogger("fin-data.aspd.mootdx")

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)

F10_CATEGORIES = (
    "最新提示", "公司概况", "财务分析", "股东研究", "股本结构",
    "资本运作", "业内点评", "行业分析", "公司大事",
)

# 空正文的报错里带这两句。路由把它当 data_not_found，日更不要当断线重试。
_F10_EMPTY_MARKERS = ("请求分类无内容", "该股不存在")
_F10_TRANSPORT_MARKERS = ("failed after reconnect", "TCP failed")


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        v = float(raw)
        return v if v > 0 else default
    except ValueError:
        return default


# 长时间空闲后强制重建 client。中间设备（防火墙 / NAT / ISP）会在长
# idle TCP 上踢掉连接，pytdx 不做 keepalive，下次调用会撞 ENOTCONN。
# 默认 5 分钟。
MOOTDX_IDLE_RESET_SEC = _env_float("ASPD_MOOTDX_IDLE_RESET_SEC", 300.0)

TENCENT_QUOTE_URL = "https://qt.gtimg.cn/q={symbols}&_={ts_ms}"

# 可能表示 TCP 断了 / 服务器拒了 / 协议解析坏了的异常类型 — 命中后重连重试一次
_TCP_BROKEN_TYPES = (
    ConnectionResetError, ConnectionAbortedError, ConnectionRefusedError,
    BrokenPipeError, TimeoutError, OSError, EOFError,
)

_lock = threading.Lock()
_client: Quotes | None = None
_last_used_at: float = 0.0

T = TypeVar("T")


class MootdxError(RuntimeError):
    """mootdx 调用失败 — TCP 断 / 服务器无响应 / 解析异常。路由层 catch 返回 503。"""


def is_empty_f10_error(exc: BaseException) -> bool:
    """目录或正文为空。不是断线，再请求同一只股票还是空的。"""
    text = str(exc or "")
    if any(marker in text for marker in _F10_TRANSPORT_MARKERS):
        return False
    return any(marker in text for marker in _F10_EMPTY_MARKERS)


def _build_client() -> Quotes:
    """新建（或重建）mootdx client，让 mootdx 内部重新选最快服务器。"""
    return Quotes.factory(market="std")


def _reset_client_locked() -> Quotes:
    """**Caller must hold _lock**. 强制重建 client，更新 _last_used_at。"""
    global _client, _last_used_at
    log.info("aspd.mootdx.reset_client (force rebuild + server reselect)")
    _client = _build_client()
    _last_used_at = time.time()
    return _client


def _with_client(op: Callable[[Quotes], T], op_name: str) -> T:
    """统一入口：进程级锁 + idle 重建 + TCP 断重连重试一次。

    流程：
      1. acquire lock
      2. 若 idle > MOOTDX_IDLE_RESET_SEC 或首次 → 重建 client
      3. try op(client) → 成功更新 last_used_at 返回
      4. 失败若是 TCP 类异常 → 重建 client 重试一次
      5. 再失败 → 抛 MootdxError
    """
    global _client, _last_used_at
    with _lock:
        # idle 太久或首次 → 重建
        if _client is None or (
            _last_used_at > 0 and (time.time() - _last_used_at) > MOOTDX_IDLE_RESET_SEC
        ):
            if _client is not None:
                log.info(
                    "aspd.mootdx.idle_reset op=%s idle=%.0fs threshold=%.0fs",
                    op_name, time.time() - _last_used_at, MOOTDX_IDLE_RESET_SEC,
                )
            _client = _build_client()

        t0 = time.time()
        # 第一次尝试
        try:
            result = op(_client)
            _last_used_at = time.time()
            record_ok("mootdx.tcp7709",
                      extra={"latency_ms": round((time.time() - t0) * 1000, 1),
                             "last_op": op_name})
            return result
        except _TCP_BROKEN_TYPES as e:
            log.warning(
                "aspd.mootdx.tcp_broken op=%s err=%s; reconnecting and retry once",
                op_name, e,
            )
        except Exception:  # noqa: BLE001
            # 其它异常不重试，直接冒泡（让 caller 决定）
            raise

        # 重建后重试一次
        _reset_client_locked()
        try:
            result = op(_client)
            _last_used_at = time.time()
            record_ok("mootdx.tcp7709",
                      extra={"latency_ms": round((time.time() - t0) * 1000, 1),
                             "last_op": op_name, "reconnected": True})
            return result
        except Exception as e:  # noqa: BLE001
            msg = f"{op_name} failed after reconnect: {type(e).__name__}: {e}"
            record_fail("mootdx.tcp7709", error=msg)
            raise MootdxError(msg) from e


def _get_client() -> Quotes:
    """单例：首次会自动选最快服务器（mootdx 内部），后续复用。

    新代码应优先用 `_with_client(op, name)` —— 自带 idle 保活 + TCP 断重试。
    本函数保留是给未来需要直接拿 client 的调用方。
    """
    global _client
    if _client is None:
        with _lock:
            if _client is None:
                _client = _build_client()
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

    def _op(client: Quotes) -> dict[str, str]:
        out: dict[str, str] = {}
        # 先用 F10C 获取该股票实际可用的 F10 分类
        catalog_ok = True
        try:
            available = client.F10C(symbol=code)
        except _TCP_BROKEN_TYPES:
            raise
        except Exception as e:
            log.warning("mootdx.f10c.fail code=%s err=%s", code, e)
            available = []
            catalog_ok = False
        available_names: set[str] = set()
        for item in available or []:
            name = item.get("name") if isinstance(item, dict) else getattr(item, "name", None)
            if isinstance(name, str) and name:
                available_names.add(name)

        # Older mootdx/pytdx clients may not expose F10C. In that mode F10(name="")
        # returns a full category dict; use it before attempting per-category calls.
        if not available_names:
            try:
                raw_all = client.F10(symbol=code, name="")
            except _TCP_BROKEN_TYPES:
                raise
            except Exception:
                log.warning("mootdx.f10.full.fail code=%s", code)
                catalog_ok = False
            else:
                if isinstance(raw_all, dict):
                    for cat in cats:
                        text = raw_all.get(cat)
                        if isinstance(text, str) and text:
                            out[cat] = text
                    return out
                if isinstance(raw_all, str) and raw_all and len(cats) == 1:
                    return {cats[0]: raw_all}
                # 目录接口正常且全文也是空的。按类再调 F10 只会把同一条目录请求重复 9 遍。
                # F10C 自己抛错时不走这里，留给下面的按类兜底。
                if catalog_ok and not raw_all:
                    log.info("mootdx.f10.empty code=%s catalog empty", code)
                    return out

        # 只请求真正可用的分类
        for cat in cats:
            if available_names and cat not in available_names:
                log.info("mootdx.f10.skip code=%s cat=%s (unavailable)", code, cat)
                continue
            try:
                raw = client.F10(symbol=code, name=cat)
            except _TCP_BROKEN_TYPES:
                raise
            except Exception:
                log.warning("mootdx.f10.fail code=%s cat=%s", code, cat)
                continue
            if isinstance(raw, str) and raw:
                out[cat] = raw
            elif isinstance(raw, dict):
                text = raw.get(cat)
                if isinstance(text, str) and text:
                    out[cat] = text
        return out

    out = _with_client(_op, f"f10({code})")
    if not out:
        raise MootdxError(f"f10 returned empty for {code}: 请求分类无内容 / 该股不存在")
    return out


def _market_prefix(code: str) -> str:
    if code.startswith(("5", "6", "9")):
        return "sh"
    if code.startswith(("4", "8")):
        return "bj"
    return "sz"


def _tencent_symbol(code: str) -> str:
    return f"{_market_prefix(code)}{code}"


def _parse_float(v: Any) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _parse_int(v: Any) -> int:
    try:
        return int(float(v))
    except (TypeError, ValueError):
        return 0


def _parse_tencent_time(ts: str) -> str:
    ts = (ts or "").strip()
    if len(ts) != 14 or not ts.isdigit():
        return ts
    try:
        return datetime(
            int(ts[0:4]), int(ts[4:6]), int(ts[6:8]),
            int(ts[8:10]), int(ts[10:12]), int(ts[12:14]),
        ).strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return ts


def _json_scalar(v: Any) -> Any:
    """把 pandas/numpy 标量转成 FastAPI JSON 可编码的 Python 标量。"""
    if v is None:
        return None
    try:
        if hasattr(v, "item"):
            v = v.item()
    except Exception:  # noqa: BLE001
        pass
    if isinstance(v, (str, bool, int, float)):
        return v
    return str(v)


def _mootdx_quote_rows(df: Any) -> list[dict[str, Any]]:
    if df is None or len(df) == 0:
        return []

    keep = [
        "code", "price", "last_close", "pre_close", "open", "high", "low",
        "vol", "zongliang", "amount", "cur_vol", "xianliang",
        "bid1", "bid2", "bid3", "bid4", "bid5",
        "ask1", "ask2", "ask3", "ask4", "ask5",
        "bid_vol1", "bid_vol2", "bid_vol3", "bid_vol4", "bid_vol5",
        "ask_vol1", "ask_vol2", "ask_vol3", "ask_vol4", "ask_vol5",
        "servertime",
    ]
    rows: list[dict[str, Any]] = []
    for _, row in df.iterrows():
        item: dict[str, Any] = {"source": "mootdx.tcp7709"}
        for k in keep:
            if k in df.columns:
                item[k] = _json_scalar(row[k])
        if "last_close" not in item and "pre_close" in item:
            item["last_close"] = item.pop("pre_close")
        if "vol" not in item and "zongliang" in item:
            item["vol"] = item.pop("zongliang")
        if "cur_vol" not in item and "xianliang" in item:
            item["cur_vol"] = item.pop("xianliang")
        rows.append(item)
    return rows


def _quote_rows_usable(rows: list[dict[str, Any]], requested_count: int) -> bool:
    if len(rows) != requested_count:
        return False
    return any(_parse_float(row.get("price")) > 0 for row in rows)


def _amount_from_tencent(fields: list[str]) -> float:
    if len(fields) > 35:
        parts = fields[35].split("/")
        if len(parts) >= 3:
            amount = _parse_float(parts[2])
            if amount:
                return amount
    if len(fields) > 57:
        return _parse_float(fields[57]) * 10000
    return 0.0


def _fetch_tencent_quote_rows(codes: list[str]) -> list[dict[str, Any]]:
    symbols = [_tencent_symbol(code) for code in codes]
    url = TENCENT_QUOTE_URL.format(symbols=",".join(symbols), ts_ms=int(time.time() * 1000))
    t0 = time.time()
    try:
        r = requests.get(url, headers={"User-Agent": UA}, timeout=5)
    except requests.exceptions.RequestException as e:
        msg = f"tencent quote GET failed: {type(e).__name__}: {e}"
        record_fail("tencent.qt.gtimg.quote5", error=msg, upstream_url=url)
        raise MootdxError(msg) from e
    if not (200 <= r.status_code < 300):
        msg = f"tencent quote HTTP {r.status_code}: {r.text[:200]}"
        record_fail("tencent.qt.gtimg.quote5", error=msg, status_code=r.status_code, upstream_url=url)
        raise MootdxError(msg)

    r.encoding = "gbk"
    rows_by_code: dict[str, dict[str, Any]] = {}
    for line in (r.text or "").splitlines():
        if "=" not in line:
            continue
        _, data_part = line.split("=", 1)
        data_part = data_part.strip().rstrip(";").strip()
        if data_part.startswith('"') and data_part.endswith('"'):
            data_part = data_part[1:-1]
        fields = data_part.split("~")
        if len(fields) < 29:
            continue
        code = fields[2].strip()
        if code not in codes:
            continue
        item: dict[str, Any] = {
            "source": "tencent.qt.gtimg.cn",
            "code": code,
            "name": fields[1],
            "price": _parse_float(fields[3]),
            "last_close": _parse_float(fields[4]),
            "open": _parse_float(fields[5]),
            "high": _parse_float(fields[33]) if len(fields) > 33 else 0.0,
            "low": _parse_float(fields[34]) if len(fields) > 34 else 0.0,
            "vol": _parse_int(fields[6]),
            "amount": _amount_from_tencent(fields),
            "servertime": _parse_tencent_time(fields[30]) if len(fields) > 30 else "",
        }
        for level in range(1, 6):
            bid_idx = 9 + (level - 1) * 2
            ask_idx = 19 + (level - 1) * 2
            item[f"bid{level}"] = _parse_float(fields[bid_idx]) if len(fields) > bid_idx else 0.0
            item[f"bid_vol{level}"] = _parse_int(fields[bid_idx + 1]) if len(fields) > bid_idx + 1 else 0
            item[f"ask{level}"] = _parse_float(fields[ask_idx]) if len(fields) > ask_idx else 0.0
            item[f"ask_vol{level}"] = _parse_int(fields[ask_idx + 1]) if len(fields) > ask_idx + 1 else 0
        rows_by_code[code] = item

    rows = [rows_by_code[code] for code in codes if code in rows_by_code]
    if not rows:
        msg = "tencent quote returned empty"
        record_fail("tencent.qt.gtimg.quote5", error=msg, upstream_url=url)
        raise MootdxError(msg)
    record_ok(
        "tencent.qt.gtimg.quote5",
        extra={"latency_ms": round((time.time() - t0) * 1000, 1), "count": len(rows)},
    )
    return rows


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

    def _op(client: Quotes):
        return client.quotes(symbol=codes)

    mootdx_error: Exception | None = None
    rows: list[dict[str, Any]] = []
    try:
        df = _with_client(_op, f"quotes({len(codes)} codes)")
    except _TCP_BROKEN_TYPES as e:
        mootdx_error = MootdxError(f"quotes TCP failed: {type(e).__name__}: {e}")
    except MootdxError as e:
        mootdx_error = e
    except Exception as e:  # noqa: BLE001
        mootdx_error = MootdxError(f"quotes failed: {type(e).__name__}: {e}")
    else:
        rows = _mootdx_quote_rows(df)
        if _quote_rows_usable(rows, len(codes)):
            return rows

    try:
        fallback_rows = _fetch_tencent_quote_rows(codes)
    except MootdxError as e:
        if mootdx_error:
            raise MootdxError(f"{mootdx_error}; fallback failed: {e}") from e
        if rows:
            return rows
        raise
    return fallback_rows


def transaction_recent(code: str, offset: int = 30) -> list[dict[str, Any]]:
    """最近 N 笔逐笔成交。盘后返回空数组（mootdx 限制）。

    参数：
        code: 6 位股票代码
        offset: 最近 N 笔，1-2000
    返回：[{time, price, vol, num, buyorsell}]
    """
    if not (1 <= offset <= 2000):
        raise MootdxError(f"offset 必须 1-2000，给了 {offset}")

    def _op(client: Quotes):
        return client.transaction(symbol=code, start=0, offset=offset)

    try:
        df = _with_client(_op, f"transaction({code},offset={offset})")
    except _TCP_BROKEN_TYPES as e:
        raise MootdxError(f"transaction TCP failed: {type(e).__name__}: {e}") from e
    except MootdxError:
        raise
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
