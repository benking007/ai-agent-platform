#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""韩国关税厅品目别进出口（HS）；MOTIE 월간 수출입동향。"""

from __future__ import annotations

import http.cookiejar
import json
import re
import urllib.parse
import urllib.request

from . import common

NAME = "korea"
ENG_HOME = "https://tradedata.go.kr/cts/index_eng.do"
ENG_PAGE = "https://tradedata.go.kr/cts/hmpgEng/openETS0200013Q.do"
ENG_QUERY = "https://tradedata.go.kr/cts/hmpgEng/retrieveTradeHsCodeEng.do"
_HS_COL = {2: "HS2_SGN", 4: "HS4_SGN", 6: "HS6_SGN", 10: "HS10_SGN"}


def _hs(hs):
    raw = str(hs).replace(".", "").strip()
    return raw or "8542"


def _published_month():
    from datetime import date

    today = date.today()
    year, month = today.year, today.month - 1
    if today.day < 15:
        month -= 1
    if month <= 0:
        year, month = year - 1, month + 12
    return year, month


def _eng_post(data):
    cj = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(cj), urllib.request.ProxyHandler({}))

    def _open(url, form=None):
        headers = {
            "User-Agent": common.UA,
            "Referer": ENG_HOME,
            "X-Requested-With": "XMLHttpRequest",
            "Accept": "application/json, text/javascript, */*; q=0.01",
        }
        body = None
        if form is not None:
            body = urllib.parse.urlencode(form).encode()
            headers["Content-Type"] = "application/x-www-form-urlencoded; charset=UTF-8"
        req = urllib.request.Request(url, data=body, headers=headers)
        with opener.open(req, timeout=60) as resp:
            return resp.read()

    try:
        _open(ENG_HOME)
        _open(ENG_PAGE, {"menuId": "ETS_MNE_10200000"})
        raw = _open(ENG_QUERY, data)
    except Exception as e:
        raise RuntimeError(f"韩国关税厅 HS 查询失败: {e}") from e
    try:
        return json.loads(raw.decode("utf-8", errors="replace"))
    except json.JSONDecodeError as e:
        raise RuntimeError(f"韩国关税厅返回非 JSON。{raw[:180]!r}") from e


def monthly(hs="8542", start=None, end=None, limit=24):
    cmd = _hs(hs)
    col = _HS_COL.get(len(cmd))
    if col is None:
        raise RuntimeError("HS 位数应为 2、4、6 或 10")
    end_y, end_m = _published_month()
    if end:
        end_y, end_m = int(end[:4]), int(end[4:6] if len(end) >= 6 else end[5:7])
    if start:
        fr = start.replace("-", "")
    else:
        fr = f"{end_y - 4}{end_m:02d}"
    to = f"{end_y}{end_m:02d}"
    form = {
        "priodKind": "MON",
        "priodFr": fr,
        "priodTo": to,
        "langTpcd": "ENG",
        "ttwgTpcd": "1000",
        "showPagingLine": "100",
        "sortColumn": "",
        "sortOrder": "",
        "hsSgnGrpCol": col,
        "hsSgnWhrCol": col,
        "hsSgn": cmd,
        "subHsSgn": "Y" if len(cmd) == 2 else "",
    }
    rows = []
    page = 1
    total = None
    while True:
        payload = _eng_post(dict(form, selectPaging=str(page)))
        items = payload.get("items") or []
        total = int(payload.get("count") or 0)
        if not items:
            break
        for r in items:
            period = str(r.get("priodTitle") or "").replace(".", "-")
            code = str(r.get("hsSgn") or "").strip()
            if not period or not code:
                continue
            rows.append(
                {
                    "period": period,
                    "hs": code,
                    "item": r.get("englPrlstNm"),
                    "export_usd_th": common.to_float(r.get("expUsdAmt")),
                    "import_usd_th": common.to_float(r.get("impUsdAmt")),
                    "export_ton": common.to_float(r.get("expTtwg")),
                    "import_ton": common.to_float(r.get("impTtwg")),
                }
            )
        if page * 100 >= total:
            break
        page += 1
    if not rows:
        raise RuntimeError(f"韩国关税厅 HS {cmd} 无数据。页面：{ENG_HOME} → By H.S. Code")
    rows.sort(key=lambda r: (r["period"], r["hs"]), reverse=True)
    rows = rows[: int(limit)]
    return rows, {
        "source": "KCS tradedata.go.kr",
        "page": ENG_HOME,
        "hs": cmd,
        "sub_hs": len(cmd) == 2,
        "unit": "thousand USD, ton",
        "count": len(rows),
    }


MOTIE_LIST = "https://www.motie.go.kr/kor/article/ATCL3f49a5a8c"
MOTIE_SEARCH = MOTIE_LIST + "?searchType=title&searchKeyword=%EC%88%98%EC%B6%9C%EC%9E%85%EB%8F%99%ED%96%A5"
MOTIE_ITEM_RE = re.compile(
    r'href="(/kor/article/ATCL3f49a5a8c/(\d+)/view[^"]*)"[^>]*>\s*<i>([^<]+)</i>'
)
MOTIE_PRECISE = re.compile(
    r"반도체\s*수출\s*\(\s*([0-9.]+)\s*억\s*달러\s*,\s*\+?(-?[0-9.]+)\s*%"
)
MOTIE_HEAD = re.compile(r"반도체\s*수출\s*([0-9.]+)\s*억\s*달러")
MOTIE_YOY = re.compile(r"반도체\s*수출은\s*\+?(-?[0-9.]+)\s*%")


def _motie_keep(title):
    if any(x in title for x in ("ICT", "정보통신", "전략물자")):
        return False
    return "수출입동향" in title.replace(" ", "")


def motie(limit=6):
    html = common.http_get_text(MOTIE_SEARCH)
    items = MOTIE_ITEM_RE.findall(html)
    seen = set()
    candidates = []
    for href, aid, title in items:
        title = title.strip()
        if not _motie_keep(title) or aid in seen:
            continue
        seen.add(aid)
        pm = re.search(r"(\d{4})년\s*(\d{1,2})월", title)
        if not pm:
            continue
        candidates.append((href, title, pm))
        if len(candidates) >= int(limit):
            break
    rows = []
    for href, title, pm in candidates:
        url = "https://www.motie.go.kr" + href.split("?")[0]
        art = common.http_get_text(url)
        text = common.strip_tags(art).replace("\xa0", " ")
        usd_100mn = None
        yoy = None
        prec = MOTIE_PRECISE.search(text)
        if prec:
            usd_100mn = common.to_float(prec.group(1))
            yoy = common.to_float(prec.group(2))
        else:
            hm = MOTIE_HEAD.search(text)
            if hm:
                usd_100mn = common.to_float(hm.group(1))
            ym = MOTIE_YOY.search(text)
            if ym:
                yoy = common.to_float(ym.group(1))
        if usd_100mn is None:
            continue
        rows.append(
            {
                "period": f"{pm.group(1)}-{int(pm.group(2)):02d}",
                "export_usd_100mn": usd_100mn,
                "yoy_pct": yoy,
                "unit": "亿美元",
                "title": title,
                "url": url,
            }
        )
    if not rows:
        extra = common.strip_tags(html)
        if candidates:
            href, title, pm = candidates[0]
            url = "https://www.motie.go.kr" + href.split("?")[0]
            extra = common.strip_tags(common.http_get_text(url))
        return common.handoff_unparsed(
            text=extra,
            stem="korea-motie",
            url=MOTIE_SEARCH,
            reason="MOTIE 正则未抽出半导体出口，请阅读全文。",
        )
    return rows, {
        "page": MOTIE_SEARCH,
        "note": "MOTIE 월간 수출입동향通关速报，不是 UNIPASS HS 终值",
        "count": len(rows),
    }
