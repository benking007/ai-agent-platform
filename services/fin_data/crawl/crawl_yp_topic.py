#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
优品题材挖掘（新题材）抓取脚本。

目标：
  - 调用优品题材左侧接口 getTSDataNewThemeByDate 获取某日题材列表
  - 调用右侧接口 stockExtDetail 获取题材下个股列表
  - 将结果落入 SQLite 的 yp_topic_daily / yp_topic_stocks 表

说明：
  - 接口参数名可能会调整，请结合浏览器 Network 面板实际参数进行修正。
  - 默认假设：
      * 左侧：GET https://prx.upchina.com/json/specialTheme/getTSDataNewThemeByDate?effectiveTime=YYYYMMDD
      * 右侧：GET https://hsprx.upchina.com/json/stockextweb/stockExtDetail?plateCode=...&effectiveTime=YYYYMMDD
    若实际不同，请调整 build_left_url / build_right_url 的实现。
"""

import argparse
import json
import os
import ssl
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urljoin
from urllib.request import Request, urlopen

try:  # 直跑脚本时 sys.path[0] 是 crawl/；作为包导入时走 crawl._repo_root。
    import _repo_root  # type: ignore  # noqa: F401
except ModuleNotFoundError:  # pragma: no cover - 包导入路径
    from crawl import _repo_root  # type: ignore  # noqa: F401
from core.db import (
    list_yp_topic_by_date,
    upsert_yp_topic_daily,
    replace_yp_topic_stocks,
)

BEIJING_TZ = timezone(timedelta(hours=8))


class TopicDataNotReady(RuntimeError):
    """目标日还没有题材：未发布、休市，或接口只回了别的日期。

    调度应记为跳过（退出码 0），不要记失败。结构损坏和上游错误仍用 RuntimeError。
    """

LEFT_API = "https://prx.upchina.com/json/specialTheme/getTSDataNewThemeByDate"
# 右侧接口使用 gateway.upchina.com，与页面源码保持一致
RIGHT_API = "https://gateway.upchina.com/json/stockextweb/stockExtDetail"

USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


def _ymd(date_str: str) -> int:
    """将 YYYY-MM-DD 转为 YYYYMMDD 整数。"""
    return int(date_str.replace("-", ""))


def _effective_ymd(value: Any) -> str:
    if value is None:
        return ""
    text = str(value).strip().replace("-", "")
    return text if len(text) == 8 and text.isdigit() else ""


def _date_str_from_yyyymmdd(v: int) -> str:
    s = str(v)
    if len(s) != 8:
        return ""
    return f"{s[0:4]}-{s[4:6]}-{s[6:8]}"


def build_left_body(date_str: str) -> Dict[str, Any]:
    """
    构造左侧题材列表接口的请求体。
    当前根据你提供的样例：{"stReq":{"uiStart":0,"uiCount":50}}
    注意：目前接口体中未显式带日期参数，日期维度由调用方自行标注为 date_str。
    若后续在 Network 中看到 stReq 中有日期字段（如 lDate/effDate 等），可在此处补上。
    """
    return {
        "stReq": {
            "uiStart": 0,
            "uiCount": 200,  # 默认多取一些，避免漏题材
        }
    }


def build_right_body(plate_code: str, date_str: str) -> Dict[str, Any]:
    """
    构造右侧题材个股列表接口的请求体。
    基于你提供的样例进行抽象：仅替换 sExt 为当前题材编码，其余保持默认。
    若后续在 Network 中发现更多关键字段（如日期），可在这里补充。
    """
    return {
        "stReq": {
            "stHeader": {
                "sSource": "题材宝-common/service/clue/getStockExtDetail",
            },
            "lDate": 0,
            "iType": 6,
            "iId": 0,
            "iExt": 0,
            "sExt": str(plate_code),
            "vFilterType": [],
            "vStock": [],
            "eColumn": 4,
            "eSort": 2,
            "iStart": 0,
            "iSize": 2000,
            "bFromCache": True,
            "stFrom": {},
            "vBitmap": [28, 64, 0, 0, 0, 0, 68, 254, 248, 32, 0, 0, 0, 48],
            "mapIncFlag": {},
            "mapReq": {},
            "bDetail": False,
            "iReqType": 1,
        }
    }


def _fetch_json(
    url: str,
    body: Dict[str, Any] | None = None,
    verify_ssl: bool = True,
) -> Dict[str, Any]:
    ctx = None
    if not verify_ssl:
        import ssl as _ssl

        ctx = _ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = _ssl.CERT_NONE
    data_bytes = None
    headers = {
        "User-Agent": USER_AGENT,
    }
    if body is not None:
        data_bytes = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json;charset=utf-8"

    req = Request(url, data=data_bytes, headers=headers, method="POST" if body is not None else "GET")
    try:
        with urlopen(req, timeout=15, context=ctx) as resp:
            text = resp.read().decode("utf-8", errors="ignore")
            try:
                return json.loads(text)
            except json.JSONDecodeError:
                raise RuntimeError(f"响应非 JSON：{url}\n{text[:200]}")
    except HTTPError as e:
        # 处理 307 等重定向：urllib 对 POST 的 307 支持不佳，这里手动跟随一次
        if e.code in (301, 302, 303, 307, 308):
            loc = e.headers.get("Location")
            if loc:
                new_url = urljoin(url, loc)
                req2 = Request(new_url, data=data_bytes, headers=headers, method=req.method)
                try:
                    with urlopen(req2, timeout=15, context=ctx) as resp2:
                        text2 = resp2.read().decode("utf-8", errors="ignore")
                        try:
                            return json.loads(text2)
                        except json.JSONDecodeError:
                            raise RuntimeError(f"重定向后响应非 JSON：{new_url}\n{text2[:200]}")
                except Exception as e2:
                    raise RuntimeError(f"重定向到 {new_url} 失败: {e2}") from e
        raise RuntimeError(f"请求失败: {url} {e}") from e
    except URLError as e:
        raise RuntimeError(f"请求失败: {url} {e}") from e


def fetch_topics_for_date(date_str: str, verify_ssl: bool = True) -> List[Dict[str, Any]]:
    """获取某日优品题材列表（左侧）。"""
    # 当前接口为 POST JSON: {"stReq":{"uiStart":0,"uiCount":50}}
    body = build_left_body(date_str)
    data = _fetch_json(LEFT_API, body=body, verify_ssl=verify_ssl)
    # 结构示例：{"stRsp": {"vThemeData": [ {...}, ... ]}}
    st_rsp = data.get("stRsp") if isinstance(data, dict) else {}
    items_all = st_rsp.get("vThemeData") or []
    if not isinstance(items_all, list):
        raise RuntimeError(f"题材列表结构异常: {items_all!r}")
    if any(not isinstance(it, dict) for it in items_all):
        raise RuntimeError(f"{date_str}: 题材列表包含非对象项")
    if not items_all:
        raise TopicDataNotReady(f"{date_str}: 题材列表为空（尚未发布或非交易日）")
    # 接口偶尔不按日期过滤；只接受明确标注为目标日期的项，不能把旧响应写入新日期。
    target_ymd = str(_ymd(date_str))
    items = [it for it in items_all if _effective_ymd(it.get("effectiveTime")) == target_ymd]
    if not items:
        raise TopicDataNotReady(
            f"{date_str}: 题材列表无目标日期数据（响应 {len(items_all)} 项，拒绝按旧数据写入）"
        )
    return items


def fetch_stocks_for_topic(
    plate_code: str,
    date_str: str,
    verify_ssl: bool = True,
) -> List[Dict[str, Any]]:
    """获取某题材下个股列表（右侧）。"""
    body = build_right_body(plate_code, date_str)
    data = _fetch_json(RIGHT_API, body=body, verify_ssl=verify_ssl)
    # 结构示例（页面源码）：data.stRsp.vDataSimple || []
    if isinstance(data, list):
        items = data
    else:
        st_rsp = data.get("stRsp") if isinstance(data, dict) else {}
        items = (
            (st_rsp.get("vDataSimple") if isinstance(st_rsp, dict) else None)
            or
            (st_rsp.get("vStockData") if isinstance(st_rsp, dict) else None)
            or (st_rsp.get("vData") if isinstance(st_rsp, dict) else None)
            or data.get("data")
            or data.get("list")
            or []
        )
    if not isinstance(items, list):
        raise RuntimeError(f"个股列表结构异常: {items!r}")
    return items


def crawl_one_date(
    date_str: str,
    verify_ssl: bool = True,
) -> None:
    """抓取单个日期的优品题材 + 个股，并写入 SQLite。"""
    topics = fetch_topics_for_date(date_str, verify_ssl=verify_ssl)
    if not topics:
        raise TopicDataNotReady(f"{date_str}: 题材列表为空（尚未发布或非交易日）")

    staged_stocks: list[list[Dict[str, Any]]] = []
    for t in topics:
        if not str(t.get("sPlateCode") or "") or not str(t.get("sPlateName") or ""):
            raise RuntimeError(f"{date_str}: 题材缺少 plate code/name，拒绝部分写入")
        plate_code = str(t.get("sPlateCode") or "")
        stocks = fetch_stocks_for_topic(plate_code, date_str, verify_ssl=verify_ssl)
        if not stocks:
            raise RuntimeError(f"{date_str}: 题材 {plate_code} 个股列表为空，拒绝覆盖")
        invalid = [
            it for it in stocks
            if not isinstance(it, dict)
            or not str(it.get("code") or "").strip()
            or not str(it.get("name") or "").strip()
        ]
        if invalid:
            raise RuntimeError(f"{date_str}: 题材 {plate_code} 个股列表包含无效项，拒绝覆盖")
        staged_stocks.append(stocks)

    # 所有上游结果先校验完，再开始写入，避免后续题材失败时留下前半批数据。
    topic_ids = upsert_yp_topic_daily(topics, date_str)
    if len(topic_ids) != len(topics) or any(not topic_id for topic_id in topic_ids):
        raise RuntimeError(f"{date_str}: 题材写入未返回完整 topic_id，拒绝继续覆盖")

    total_stocks = 0
    for topic_id, stocks in zip(topic_ids, staged_stocks):
        total_stocks += replace_yp_topic_stocks(topic_id, date_str, stocks)
    ranked_count = 0
    try:
        ranked = list_yp_topic_by_date(date_str, allow_recompute=True)
        ranked_count = len([t for t in ranked if t.get("score") is not None])
    except Exception as e:
        print(f"{date_str}: 题材排序刷新失败: {type(e).__name__}: {e}")
        raise RuntimeError(f"{date_str}: 题材排序刷新失败") from e
    print(
        f"{date_str}: 题材 {len([i for i in topic_ids if i])} 个，"
        f"个股 {total_stocks} 条，排序 {ranked_count} 个"
    )


def _trade_day_state(date_str: str) -> str:
    """返回 open / closed / unknown。日历不可用时不阻断抓取。"""
    try:
        from core.db import get_connection

        conn = get_connection()
        try:
            row = conn.execute(
                "SELECT is_trade_day FROM core_trade_calendar "
                "WHERE market IN ('SH', 'SZ') AND trade_date = %s "
                "ORDER BY market LIMIT 1",
                (date_str,),
            ).fetchone()
        finally:
            conn.close()
    except Exception:
        return "unknown"
    if not row:
        return "unknown"
    value = row["is_trade_day"] if isinstance(row, dict) else row[0]
    try:
        return "open" if int(value or 0) == 1 else "closed"
    except (TypeError, ValueError):
        return "unknown"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="优品题材挖掘数据抓取（新题材）")
    ap.add_argument(
        "--date",
        type=str,
        default="",
        help="抓取指定日期 YYYY-MM-DD（默认仅抓今日）",
    )
    ap.add_argument(
        "--days",
        type=int,
        default=0,
        help="向前回溯抓取的天数（含今日），例如 3 表示今日+前2天",
    )
    ap.add_argument(
        "--no-verify-ssl",
        action="store_true",
        help="跳过 SSL 校验（本地证书异常时使用）",
    )
    args = ap.parse_args(argv)

    if args.date:
        dates = [args.date]
    else:
        today = datetime.now(BEIJING_TZ).date()
        if args.days and args.days > 1:
            dates = [
                (today - timedelta(days=i)).strftime("%Y-%m-%d")
                for i in range(args.days)
            ]
            dates.sort()
        else:
            dates = [today.strftime("%Y-%m-%d")]

    failed_dates = []
    skipped_dates = []
    for d in dates:
        if _trade_day_state(d) == "closed":
            print(f"{d}: 跳过: 非交易日")
            skipped_dates.append(d)
            continue
        try:
            crawl_one_date(d, verify_ssl=not args.no_verify_ssl)
        except TopicDataNotReady as e:
            print(f"{d}: 跳过: {e}")
            skipped_dates.append(d)
        except Exception as e:
            print(f"{d}: 抓取失败: {e}")
            failed_dates.append(d)
    if skipped_dates:
        print(f"跳过 {len(skipped_dates)} 天（未发布或非交易日）: {', '.join(skipped_dates)}")
    return 1 if failed_dates else 0


if __name__ == "__main__":
    raise SystemExit(main())
