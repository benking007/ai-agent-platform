"""ASPD 同花顺 client — 机构一致预期 EPS。

数据源：basic.10jqka.com.cn 的个股 worth.html 静态页面。
免 key，GBK 编码 HTML 表格，pandas.read_html 解析。

只有未来 1-3 年的 EPS 一致预期（年度 / 预测机构数 / 最小 / 均值 / 最大 / 行业平均）。
更细的 PB / PE 预期需要 iwencai（Week 3）。
"""

from __future__ import annotations

from io import StringIO
from typing import Any

import pandas as pd
import requests

from clients.aspd_health import record_fail, record_ok

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0 Safari/537.36"
)

WORTH_URL_TPL = "https://basic.10jqka.com.cn/new/{code}/worth.html"

_SESSION = requests.Session()
_SESSION.headers.update({"User-Agent": UA, "Referer": "https://basic.10jqka.com.cn/"})


class ThsError(RuntimeError):
    """同花顺请求 / 解析失败。路由层 catch 后返回 503。"""

    def __init__(self, msg: str, *, status_code: int | None = None, url: str | None = None):
        super().__init__(msg)
        self.status_code = status_code
        self.url = url


def eps_forecast(code: str) -> list[dict[str, Any]]:
    """返回机构一致预期 EPS 表。

    返回结构：
        [{year: 2026, n_institutions: 13, eps_min: 0.94, eps_avg: 1.06,
          eps_max: 1.15, industry_avg: 1.13}, ...]
        通常包含未来 2-3 年的预期。空数组 = 上游页面没有该股的预期数据
        （新股 / 偏门股 / 退市股常见，不算错误）。
    """
    url = WORTH_URL_TPL.format(code=code)
    try:
        r = _SESSION.get(url, timeout=15, allow_redirects=True)
    except requests.exceptions.RequestException as e:
        msg = f"ths.eps GET failed: {type(e).__name__}: {e}"
        record_fail("ths.10jqka.worth", error=msg, upstream_url=url)
        raise ThsError(msg, status_code=None, url=url) from e
    if not (200 <= r.status_code < 300):
        msg = f"ths.eps HTTP {r.status_code}"
        record_fail("ths.10jqka.worth", error=msg, status_code=r.status_code, upstream_url=url)
        raise ThsError(msg, status_code=r.status_code, url=url)

    # 同花顺页面是 GBK 编码
    r.encoding = "gbk"
    try:
        dfs = pd.read_html(StringIO(r.text))
    except ValueError:
        # 页面里没有表格 = 新股 / 偏门股，返回空而不是失败
        record_ok("ths.10jqka.worth", extra={"count": 0, "note": "no_table"})
        return []

    target = _find_eps_table(dfs)
    if target is None:
        record_ok("ths.10jqka.worth", extra={"count": 0, "note": "no_eps_table"})
        return []
    rows = _normalize_eps_rows(target)
    record_ok("ths.10jqka.worth", extra={"count": len(rows)})
    return rows


def _find_eps_table(dfs: list[pd.DataFrame]) -> pd.DataFrame | None:
    """从所有表格里找 EPS 一致预期表。判据：列名同时包含「年度」「预测机构数」「均值」。"""
    for df in dfs:
        cols = [str(c).strip() for c in df.columns]
        col_set = set(cols)
        if "年度" in col_set and "预测机构数" in col_set and "均值" in col_set:
            return df
    return None


def _normalize_eps_rows(df: pd.DataFrame) -> list[dict[str, Any]]:
    """把同花顺中文列名表格转成英文键名 list[dict]。"""
    out: list[dict[str, Any]] = []
    for _, row in df.iterrows():
        try:
            year = int(row.get("年度"))
        except (TypeError, ValueError):
            continue
        out.append({
            "year": year,
            "n_institutions": _as_int(row.get("预测机构数")),
            "eps_min": _as_float(row.get("最小值")),
            "eps_avg": _as_float(row.get("均值")),
            "eps_max": _as_float(row.get("最大值")),
            "industry_avg": _as_float(row.get("行业平均数")),
        })
    return out


def _as_int(v: Any) -> int:
    try:
        return int(v)
    except (TypeError, ValueError):
        return 0


def _as_float(v: Any) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0
