"""港股日线备用源。东财不复权为主，腾讯不复权 day 兜底。不使用雅虎。

口径与 Tushare ``hk_daily`` 对齐（文档 doc_id=192，不复权）：

* ``open/high/low/close`` 为不复权价格。东财 ``fqt=0``。腾讯只读 ``day``，
  不读 ``qfqday`` / ``hfqday``。
* ``vol`` 为股。两边的浮点串先按四舍五入收成整数。公开样例
  ``00001.HK`` 20190904 的 Tushare ``vol=8212577`` 与腾讯 day 一致；
  东财和腾讯对 ``02800.HK`` 2026-10-06 只差 1 股。
* ``amount`` 为港元（Tushare 写「元」）。东财有这一列，``amount/vol`` 落在
  当日高低价之间。腾讯 day 没有成交额，写 ``NULL``，不用盘中快照凑。
* ``pre_close/change/pct_chg`` 用序列里上一根 bar 的收盘价推算。窗口外多取
  15 个日历日，只为了填请求区间第一根的昨收，那些日期不返回。
* 东财成功但当天没有 bar，视为无成交，不再问腾讯。腾讯会给零成交日补
  ``vol=0`` 的占位，那种行和东财缺行一样不当成行情。
* 东财 HTTP 失败、空回复或 ``rc!=0`` 才问腾讯。``rc!=0`` 不能当成无成交：
  这台机器上东财偶发 ``rc=102`` / 空回复，流动性好的代码也会中招。

每条请求都带 User-Agent。超时、重试、进程内最小间隔都有。连续多次东财失败后
短时间直接走腾讯，避免一只代码把失败重试乘进夜间预算。
"""

from __future__ import annotations

import json
import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_HALF_UP
from typing import Any, Callable, Mapping, Sequence
from urllib.parse import quote

from core.symbol_utils import SymbolError, parse_symbol

SOURCE_EASTMONEY = "eastmoney"
SOURCE_TENCENT = "tencent"
ADJUST = "none"

EASTMONEY_URLS: tuple[str, ...] = (
    "https://push2his.eastmoney.com/api/qt/stock/kline/get",
    "https://33.push2his.eastmoney.com/api/qt/stock/kline/get",
)
TENCENT_URL = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/122.0.0.0 Safari/537.36"
)
EASTMONEY_REFERER = "https://quote.eastmoney.com/"
TENCENT_REFERER = "https://gu.qq.com/"

# 东财 fields2：日期、开、收、高、低、量（股）、额（港元）。fqt=0 不复权。
EASTMONEY_FIELDS2 = "f51,f52,f53,f54,f55,f56,f57"
EASTMONEY_FIELDS1 = "f1,f2,f3,f4,f5,f6"
EASTMONEY_LIMIT = 10_000
TENCENT_PAGE = 640
LOOKBACK_DAYS = 15

DEFAULT_TIMEOUT_S = 15.0
DEFAULT_MIN_INTERVAL_S = 0.8
DEFAULT_ATTEMPTS = 2
DEFAULT_FAILURE_THRESHOLD = 3
DEFAULT_COOLDOWN_S = 120.0

HttpGet = Callable[[str, Mapping[str, str], float], tuple[int, bytes]]
Sleeper = Callable[[float], None]
Clock = Callable[[], float]


def fallback_enabled() -> bool:
    raw = os.environ.get("FIN_DATA_HK_DAILY_FALLBACK", "1").strip().lower()
    return raw not in {"0", "false", "no", "off"}


def fallback_policy() -> dict[str, Any]:
    """给 dry-run 和 PR 说明用的固定口径，不发请求。"""

    return {
        "primary": SOURCE_EASTMONEY,
        "secondary": SOURCE_TENCENT,
        "adjust": ADJUST,
        "vol_unit": "share",
        "amount_unit": "HKD",
        "eastmoney_amount": "HKD",
        "tencent_amount": None,
        "eastmoney_fqt": 0,
        "tencent_field": "day",
        "write": (
            "only vol>0; insert missing (ts_code, trade_date); "
            "do not replace an existing row"
        ),
        "no_trade": "eastmoney omits the day, or tencent vol<=0; neither is written",
        "yahoo": False,
    }


def select_fallback(
    *,
    injected: bool,
    override: Callable[..., Any] | None,
) -> Callable[..., Any] | None:
    """生产路径在 Tushare 客户端也是默认实现时才接备用源。

    单测注入了 Tushare fetcher 又不传 override 时，不会碰网络。
    显式传入的 override 不受 ``FIN_DATA_HK_DAILY_FALLBACK`` 影响。
    """

    if override is not None:
        return override
    if injected or not fallback_enabled():
        return None
    return fetch_hk_daily_fallback


@dataclass(frozen=True)
class FallbackFetch:
    """``ok`` 表示选定的源正常回答。没有 ``vol>0`` 的 bar 仍是 ``ok``。"""

    ok: bool
    source: str | None
    rows: tuple[dict[str, Any], ...]
    error: str | None = None

    @property
    def no_trade(self) -> bool:
        return self.ok and not self.rows


@dataclass(frozen=True)
class _Point:
    day: str
    open: Decimal
    close: Decimal
    high: Decimal
    low: Decimal
    vol: int
    amount: Decimal | None


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def _env_int(name: str, default: int) -> int:
    raw = os.environ.get(name)
    if raw is None or str(raw).strip() == "":
        return default
    try:
        value = int(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def _query(params: Mapping[str, str]) -> str:
    """保留逗号。东财 fields 和腾讯 param 都把逗号当分隔符，不能编成 %2C。"""

    return "&".join(
        f"{quote(str(key), safe='')}={quote(str(value), safe=',')}"
        for key, value in params.items()
    )


def _compact(value: Any) -> str:
    digits = "".join(ch for ch in str(value or "") if ch.isdigit())
    if len(digits) < 8:
        raise ValueError(f"invalid date: {value!r}")
    return digits[:8]


def _iso(value: Any) -> str:
    compact = _compact(value)
    return f"{compact[:4]}-{compact[4:6]}-{compact[6:8]}"


def _shift(value: Any, days: int) -> str:
    day = datetime.strptime(_compact(value), "%Y%m%d").date() + timedelta(days=days)
    return day.strftime("%Y%m%d")


def _hk_identity(raw: str) -> tuple[str, str]:
    try:
        parsed = parse_symbol(str(raw).strip(), "HK")
    except SymbolError as exc:
        raise ValueError(f"not an HK code: {raw!r}") from exc
    if parsed["market"] != "HK":
        raise ValueError(f"not an HK code: {raw!r}")
    code = str(parsed["code"])
    if len(code) != 5 or not code.isdigit():
        raise ValueError(f"not an HK code: {raw!r}")
    return code, str(parsed["symbol"])


def _quantize(value: Decimal, places: str) -> Decimal:
    return value.quantize(Decimal(places), rounding=ROUND_HALF_UP)


def _price(value: Decimal) -> float:
    return float(_quantize(value, "0.0001"))


def _vol(token: str) -> int:
    return int(_quantize(Decimal(token.strip()), "1"))


def _amount(token: str) -> Decimal | None:
    text = token.strip()
    if not text:
        return None
    return _quantize(Decimal(text), "0.01")


def _load_json(body: bytes) -> Any:
    text = body.decode("utf-8", "replace").strip().lstrip("\ufeff")
    if not text:
        raise ValueError("empty body")
    if text[0] not in "[{":
        start = text.find("(")
        end = text.rfind(")")
        if start < 0 or end <= start:
            raise ValueError("not json")
        text = text[start + 1 : end]
    return json.loads(text)


def _default_http_get(url: str, headers: Mapping[str, str], timeout: float) -> tuple[int, bytes]:
    import requests

    response = requests.get(url, headers=dict(headers), timeout=timeout)
    return int(response.status_code), response.content


def _default_client() -> "HkDailyFallbackClient":
    return HkDailyFallbackClient(
        timeout=_env_float("FIN_DATA_HK_FALLBACK_TIMEOUT", DEFAULT_TIMEOUT_S),
        min_interval=_env_float(
            "FIN_DATA_HK_FALLBACK_MIN_INTERVAL", DEFAULT_MIN_INTERVAL_S
        ),
        attempts=_env_int("FIN_DATA_HK_FALLBACK_ATTEMPTS", DEFAULT_ATTEMPTS),
    )


_SINGLETON: HkDailyFallbackClient | None = None
_SINGLETON_LOCK = threading.Lock()


def shared_client() -> HkDailyFallbackClient:
    global _SINGLETON
    with _SINGLETON_LOCK:
        if _SINGLETON is None:
            _SINGLETON = _default_client()
        return _SINGLETON


def reset_shared_client() -> None:
    global _SINGLETON
    with _SINGLETON_LOCK:
        _SINGLETON = None


class HkDailyFallbackClient:
    """带 UA、超时、重试和最小间隔的东财 / 腾讯客户端。"""

    def __init__(
        self,
        *,
        http_get: HttpGet | None = None,
        sleeper: Sleeper = time.sleep,
        clock: Clock = time.monotonic,
        timeout: float = DEFAULT_TIMEOUT_S,
        min_interval: float = DEFAULT_MIN_INTERVAL_S,
        attempts: int = DEFAULT_ATTEMPTS,
        failure_threshold: int = DEFAULT_FAILURE_THRESHOLD,
        cooldown_s: float = DEFAULT_COOLDOWN_S,
        eastmoney_urls: Sequence[str] = EASTMONEY_URLS,
    ) -> None:
        if attempts < 1:
            raise ValueError("attempts must be >= 1")
        self.http_get = http_get or _default_http_get
        self.sleeper = sleeper
        self.clock = clock
        self.timeout = timeout
        self.min_interval = min_interval
        self.attempts = attempts
        self.failure_threshold = failure_threshold
        self.cooldown_s = cooldown_s
        self.eastmoney_urls = tuple(eastmoney_urls)
        self._last_at: float | None = None
        self._em_failures = 0
        self._em_skip_until = 0.0
        self._host_index = 0

    def fetch(self, ts_code: str, start: str, end: str) -> FallbackFetch:
        code, symbol = _hk_identity(ts_code)
        start_day = _compact(start)
        end_day = _compact(end)
        if end_day < start_day:
            raise ValueError("end before start")
        lookback = _shift(start_day, -LOOKBACK_DAYS)
        if self.clock() < self._em_skip_until:
            eastmoney_error = "eastmoney skipped after repeated failures"
        else:
            payload, eastmoney_error = self._eastmoney(code, lookback, end_day)
            if payload is not None:
                self._em_failures = 0
                self._em_skip_until = 0.0
                rows = _rows_from_points(payload, start_day, end_day, symbol, SOURCE_EASTMONEY)
                return FallbackFetch(True, SOURCE_EASTMONEY, tuple(rows), None)
            self._em_failures += 1
            if self._em_failures >= self.failure_threshold:
                self._em_skip_until = self.clock() + self.cooldown_s
        tencent, tencent_error = self._tencent(code, lookback, end_day)
        if tencent is not None:
            rows = _rows_from_points(tencent, start_day, end_day, symbol, SOURCE_TENCENT)
            return FallbackFetch(True, SOURCE_TENCENT, tuple(rows), None)
        error = f"eastmoney: {eastmoney_error}; tencent: {tencent_error}"
        if _rate_limited(eastmoney_error) or _rate_limited(tencent_error):
            error = "rate limit: " + error
        return FallbackFetch(False, None, (), error[:300])

    def _pace(self) -> None:
        now = self.clock()
        if self._last_at is not None:
            wait = self.min_interval - (now - self._last_at)
            if wait > 0:
                self.sleeper(wait)
        self._last_at = self.clock()

    def _get(self, url: str, headers: Mapping[str, str]) -> tuple[bytes | None, str | None]:
        last = "no attempt"
        for attempt in range(self.attempts):
            self._pace()
            try:
                status, body = self.http_get(url, headers, self.timeout)
            except Exception as exc:  # noqa: BLE001 - retry transport failures
                last = f"{exc.__class__.__name__}: {exc}"
                self._backoff(attempt)
                continue
            if status == 429 or status >= 500:
                last = f"HTTP {status}"
                self._backoff(attempt)
                continue
            if status != 200 or not body:
                return None, f"HTTP {status}"
            return body, None
        return None, last

    def _backoff(self, attempt: int) -> None:
        self.sleeper(0.4 * (attempt + 1))

    def _eastmoney(
        self, code: str, start: str, end: str
    ) -> tuple[list[_Point] | None, str | None]:
        order = list(range(len(self.eastmoney_urls)))
        if self._host_index in order:
            order.remove(self._host_index)
            order.insert(0, self._host_index)
        errors: list[str] = []
        for index in order:
            points, error, truncated = self._eastmoney_once(
                self.eastmoney_urls[index], code, start, end
            )
            if points is None:
                errors.append(error or "eastmoney failed")
                continue
            self._host_index = index
            if truncated:
                points = self._eastmoney_split(self.eastmoney_urls[index], code, start, end)
            return points, None
        return None, "; ".join(errors) or "eastmoney failed"

    def _eastmoney_split(self, url: str, code: str, start: str, end: str) -> list[_Point]:
        if start >= end:
            points, _error, _truncated = self._eastmoney_once(url, code, start, end)
            return points or []
        span = (
            datetime.strptime(end, "%Y%m%d").date()
            - datetime.strptime(start, "%Y%m%d").date()
        ).days
        if span <= 0:
            points, _error, _truncated = self._eastmoney_once(url, code, start, end)
            return points or []
        mid = _shift(start, span // 2)
        right = _shift(mid, 1)
        left_points = self._eastmoney_window(url, code, start, mid)
        right_points = self._eastmoney_window(url, code, right, end)
        return _dedupe_points(left_points + right_points)

    def _eastmoney_window(self, url: str, code: str, start: str, end: str) -> list[_Point]:
        points, _error, truncated = self._eastmoney_once(url, code, start, end)
        if points is None:
            return []
        if truncated and start < end:
            return self._eastmoney_split(url, code, start, end)
        return points

    def _eastmoney_once(
        self, url: str, code: str, start: str, end: str
    ) -> tuple[list[_Point] | None, str | None, bool]:
        query = _query(
            {
                "secid": f"116.{code}",
                "klt": "101",
                "fqt": "0",
                "beg": start,
                "end": end,
                "lmt": str(EASTMONEY_LIMIT),
                "fields1": EASTMONEY_FIELDS1,
                "fields2": EASTMONEY_FIELDS2,
            }
        )
        body, error = self._get(
            f"{url}?{query}",
            {"User-Agent": USER_AGENT, "Referer": EASTMONEY_REFERER, "Accept": "*/*"},
        )
        if body is None:
            return None, error, False
        try:
            payload = _load_json(body)
        except (ValueError, json.JSONDecodeError) as exc:
            return None, f"eastmoney json: {exc}", False
        if not isinstance(payload, dict) or payload.get("rc") not in (0, None):
            return None, f"eastmoney rc={payload.get('rc') if isinstance(payload, dict) else 'bad'}", False
        data = payload.get("data")
        if not isinstance(data, dict):
            return None, "eastmoney data is null", False
        klines = data.get("klines") or []
        if not isinstance(klines, list):
            return None, "eastmoney klines missing", False
        points = [point for row in klines if (point := _parse_eastmoney_row(row)) is not None]
        return points, None, len(klines) >= EASTMONEY_LIMIT

    def _tencent(
        self, code: str, start: str, end: str
    ) -> tuple[list[_Point] | None, str | None]:
        cursor = start
        collected: list[_Point] = []
        guard = 0
        while cursor <= end:
            guard += 1
            if guard > 20:
                return None, "tencent page limit"
            query = _query(
                {
                    "param": f"hk{code},day,{_iso(cursor)},{_iso(end)},{TENCENT_PAGE},",
                }
            )
            body, error = self._get(
                f"{TENCENT_URL}?{query}",
                {"User-Agent": USER_AGENT, "Referer": TENCENT_REFERER, "Accept": "*/*"},
            )
            if body is None:
                return None, error
            try:
                payload = _load_json(body)
            except (ValueError, json.JSONDecodeError) as exc:
                return None, f"tencent json: {exc}"
            node = (payload.get("data") or {}).get(f"hk{code}") if isinstance(payload, dict) else None
            if not isinstance(node, dict):
                return None, "tencent payload missing"
            if "day" not in node and "qfqday" in node:
                return None, "tencent adjusted-only payload"
            day_rows = node.get("day") or []
            if not isinstance(day_rows, list):
                return None, "tencent day missing"
            page = [point for row in day_rows if (point := _parse_tencent_row(row)) is not None]
            if not page:
                break
            collected.extend(page)
            last = page[-1].day
            if last >= end or len(day_rows) < TENCENT_PAGE:
                break
            nxt = _shift(last, 1)
            if nxt <= cursor:
                break
            cursor = nxt
        return _dedupe_points(collected), None


def fetch_hk_daily_fallback(ts_code: str, start: str, end: str) -> FallbackFetch:
    """进程内共享客户端。间隔和熔断跨调用保留。"""

    return shared_client().fetch(ts_code, start, end)


def _rate_limited(error: str | None) -> bool:
    text = (error or "").lower()
    return "429" in text or "rate limit" in text


def _parse_eastmoney_row(row: Any) -> _Point | None:
    if not isinstance(row, str):
        return None
    parts = row.split(",")
    if len(parts) < 7:
        return None
    return _parse_ohlcv(parts[0], parts[1], parts[2], parts[3], parts[4], parts[5], parts[6])


def _parse_tencent_row(row: Any) -> _Point | None:
    if not isinstance(row, (list, tuple)) or len(row) < 6:
        return None
    return _parse_ohlcv(row[0], row[1], row[2], row[3], row[4], row[5], None)


def _parse_ohlcv(
    day: Any,
    open_: Any,
    close: Any,
    high: Any,
    low: Any,
    vol: Any,
    amount: Any,
) -> _Point | None:
    try:
        compact = _compact(day)
        vol_n = _vol(str(vol))
        if vol_n < 0:
            vol_n = 0
        amount_n = _amount(str(amount)) if amount is not None else None
        return _Point(
            compact,
            Decimal(str(open_).strip()),
            Decimal(str(close).strip()),
            Decimal(str(high).strip()),
            Decimal(str(low).strip()),
            vol_n,
            amount_n,
        )
    except (ArithmeticError, ValueError):
        return None


def _dedupe_points(points: Sequence[_Point]) -> list[_Point]:
    found: dict[str, _Point] = {}
    for point in points:
        found.setdefault(point.day, point)
    return [found[day] for day in sorted(found)]


def _rows_from_points(
    points: Sequence[_Point],
    start: str,
    end: str,
    symbol: str,
    source: str,
) -> list[dict[str, Any]]:
    prev: Decimal | None = None
    rows: list[dict[str, Any]] = []
    for point in _dedupe_points(points):
        pre = prev
        change = None if pre is None else point.close - pre
        pct = None
        if pre not in (None, Decimal(0)) and change is not None:
            pct = (change / pre) * Decimal(100)
        if point.close is not None:
            prev = point.close
        if point.vol <= 0 or not (start <= point.day <= end):
            continue
        rows.append(
            {
                "ts_code": symbol,
                "trade_date": point.day,
                "open": _price(point.open),
                "high": _price(point.high),
                "low": _price(point.low),
                "close": _price(point.close),
                "pre_close": None if pre is None else _price(pre),
                "change": None if change is None else _price(change),
                "pct_chg": None if pct is None else float(_quantize(pct, "0.0001")),
                "vol": point.vol,
                "amount": None if source != SOURCE_EASTMONEY or point.amount is None else float(point.amount),
                "source": source,
            }
        )
    return rows
