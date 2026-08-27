#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""自选股 API e2e：对 http://127.0.0.1:8010 自动断言并汇总 PASS/FAIL。

不新增依赖（仅 stdlib）。独立临时用户；无 DELETE /api/auth/me，结束时打印残留用户名。
POST /api/watchlist 的 type 为 schema 必填，脚本带 type=stock（调用方式规避，非后端缺陷）。
"""
from __future__ import annotations

import json
import sys
import time
import uuid
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import quote
from urllib.request import Request, urlopen

BASE = "http://127.0.0.1:8010"
QUOTE_FIELDS = ("price", "change", "day_high", "day_low", "high_52w", "low_52w")


class Runner:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str, str]] = []

    def check(self, step: str, ok: bool, evidence: str = "") -> bool:
        status = "PASS" if ok else "FAIL"
        self.rows.append((step, status, evidence))
        print(f"[{status}] {step}  {evidence}")
        return ok

    def summary(self) -> int:
        passed = sum(1 for _, s, _ in self.rows if s == "PASS")
        failed = sum(1 for _, s, _ in self.rows if s == "FAIL")
        print("----")
        print(f"steps: {len(self.rows)}, PASS: {passed}, FAIL: {failed}")
        for step, status, evidence in self.rows:
            print(f"  {status}\t{step}\t{evidence}")
        return 0 if failed == 0 else 1


def detail_text(payload: Any) -> str:
    if not isinstance(payload, dict):
        return str(payload)
    d = payload.get("detail", payload)
    if isinstance(d, str):
        return d
    return json.dumps(d, ensure_ascii=False)


def req(
    method: str,
    path: str,
    token: str | None = None,
    body: Any = None,
    timeout: float = 20,
) -> tuple[int, Any, str]:
    headers = {"Accept": "application/json"}
    data = None
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    if token:
        headers["Authorization"] = f"Bearer {token}"
    if "?" in path:
        head, query = path.split("?", 1)
        path = f"{head}?{quote(query, safe='=&')}"
    request = Request(BASE + path, data=data, headers=headers, method=method)
    try:
        with urlopen(request, timeout=timeout) as resp:
            raw = resp.read()
            text = raw.decode("utf-8", "replace")
            payload = json.loads(text) if text.strip() else None
            return int(resp.status), payload, text
    except HTTPError as exc:
        raw = exc.read()
        text = raw.decode("utf-8", "replace")
        try:
            payload = json.loads(text) if text.strip() else None
        except json.JSONDecodeError:
            payload = None
        return int(exc.code), payload, text
    except URLError as exc:
        return 0, None, str(exc.reason)


def main() -> int:
    r = Runner()
    username = f"e2e_wl_{uuid.uuid4().hex[:12]}"
    password = "pass1234"
    token = ""
    default_id = None
    test_gid = None
    auto_id = None

    print(f"BASE={BASE}  user={username}")
    print("NOTE: 无 DELETE /api/auth/me，结束后用户将残留。")

    # 1. 注册 → 登录
    code, payload, text = req(
        "POST", "/api/auth/register", body={"username": username, "password": password}
    )
    r.check(
        "1a 注册 201 且返回 token",
        code == 201 and isinstance(payload, dict) and bool(payload.get("token")),
        f"HTTP {code} id={payload.get('id') if isinstance(payload, dict) else None}",
    )
    code, payload, text = req(
        "POST", "/api/auth/login", body={"username": username, "password": password}
    )
    token = (payload or {}).get("token") if isinstance(payload, dict) else None
    r.check(
        "1b 登录 200 拿到 token",
        code == 200 and bool(token),
        f"HTTP {code} token_len={len(token or '')}",
    )
    if not token:
        print("无法继续：没有 token")
        return r.summary()

    # 2. GET groups → 自动建「默认」
    code, payload, text = req("GET", "/api/watchlist/groups", token=token)
    groups = (payload or {}).get("groups") if isinstance(payload, dict) else None
    defaults = [g for g in (groups or []) if g.get("is_default")]
    default_id = defaults[0]["id"] if defaults else None
    r.check(
        "2 GET /api/watchlist/groups 自动建默认组",
        code == 200
        and defaults
        and defaults[0].get("name") == "默认"
        and defaults[0].get("is_default") is True
        and len(defaults) == 1,
        f"HTTP {code} groups={json.dumps(groups, ensure_ascii=False)}",
    )

    # 3. POST 测试组 201；同名 409
    code, payload, text = req(
        "POST", "/api/watchlist/groups", token=token, body={"name": "测试组"}
    )
    test_gid = payload.get("id") if isinstance(payload, dict) else None
    r.check(
        "3a POST groups {name:测试组} → 201",
        code == 201 and payload.get("name") == "测试组" and payload.get("is_default") is False,
        f"HTTP {code} id={test_gid} body={text[:240]}",
    )
    code, payload, text = req(
        "POST", "/api/watchlist/groups", token=token, body={"name": "测试组"}
    )
    r.check(
        "3b 同名再 POST → 409",
        code == 409 and "已存在" in detail_text(payload),
        f"HTTP {code} detail={detail_text(payload)}",
    )

    # 4. 本地搜索
    def search(q: str) -> tuple[int, list]:
        c, p, _ = req("GET", f"/api/search/local?q={q}", token=token)
        items = (p or {}).get("items") if isinstance(p, dict) else []
        return c, items or []

    c, items = search("600519")
    hit = next((x for x in items if str(x.get("code")) == "600519"), None)
    r.check(
        "4a search q=600519 含贵州茅台/XSHG",
        c == 200
        and hit is not None
        and "茅台" in str(hit.get("name") or "")
        and hit.get("exchange") == "XSHG",
        f"HTTP {c} hit={hit}",
    )
    c, items = search("00700")
    r.check(
        "4b search q=00700 港股",
        c == 200
        and any(
            x.get("type") == "hk"
            or str(x.get("market") or "").upper() == "HK"
            or str(x.get("exchange") or "").upper() in {"HK", "HKEX"}
            for x in items
        ),
        f"HTTP {c} types={[ (x.get('code'), x.get('type'), x.get('exchange')) for x in items[:5] ]}",
    )
    c, items = search("AAPL")
    r.check(
        "4c search q=AAPL 美股",
        c == 200
        and any(
            x.get("type") == "us" or str(x.get("market") or "").upper() == "US"
            for x in items
        ),
        f"HTTP {c} types={[ (x.get('code'), x.get('type'), x.get('market')) for x in items[:5] ]}",
    )
    c, items = search("诺安")
    r.check(
        "4d search q=诺安 基金被过滤",
        c == 200
        and not any(x.get("type") == "fund" for x in items),
        f"HTTP {c} fund_left={[ (x.get('code'), x.get('name'), x.get('type')) for x in items if x.get('type')=='fund' ][:3]}",
    )

    # 5. POST watchlist（type 为 schema 必填，调用时带 stock）
    if test_gid is None:
        r.check("5a POST watchlist 201 索引补全", False, "无测试组 id，跳过")
        return r.summary()
    code, payload, text = req(
        "POST",
        "/api/watchlist",
        token=token,
        body={"symbol": "600519", "type": "stock", "group_id": test_gid},
    )
    r.check(
        "5a POST watchlist 201 名称/交易所由索引补全",
        code == 201
        and payload.get("name") == "贵州茅台"
        and payload.get("exchange") == "XSHG"
        and payload.get("symbol") == "600519"
        and payload.get("group_id") == test_gid,
        f"HTTP {code} body={text[:300]}",
    )
    code, payload, text = req(
        "POST",
        "/api/watchlist",
        token=token,
        body={"symbol": "600519", "type": "stock", "group_id": test_gid},
    )
    r.check(
        "5b 重复添加 → 409",
        code == 409,
        f"HTTP {code} detail={detail_text(payload)}",
    )

    # 6. GET watchlist 组内
    code, payload, text = req(
        "GET", f"/api/watchlist?group_id={test_gid}", token=token
    )
    items = (payload or {}).get("items") if isinstance(payload, dict) else []
    r.check(
        "6 GET /api/watchlist 条目在组内",
        code == 200 and any(x.get("symbol") == "600519" for x in items),
        f"HTTP {code} symbols={[x.get('symbol') for x in items]}",
    )

    # 7. quotes stale + 轮询至数据齐
    code, first, text = req(
        "GET", f"/api/watchlist/quotes?group_id={test_gid}", token=token
    )
    r.check(
        "7a GET quotes 含 stale 字段",
        code == 200 and isinstance(first, dict) and "stale" in first,
        f"HTTP {code} stale={first.get('stale') if isinstance(first, dict) else None} n={len((first or {}).get('items') or [])}",
    )
    last = first
    complete_item = None
    deadline = time.time() + 8
    while time.time() <= deadline:
        code, last, _ = req(
            "GET", f"/api/watchlist/quotes?group_id={test_gid}", token=token
        )
        found = next(
            (
                x
                for x in ((last or {}).get("items") or [])
                if x.get("symbol") == "600519"
            ),
            None,
        )
        if found and all(found.get(k) is not None for k in QUOTE_FIELDS):
            complete_item = found
            break
        time.sleep(1)
    snapshot = complete_item or next(
        (
            x
            for x in ((last or {}).get("items") or [])
            if x.get("symbol") == "600519"
        ),
        {},
    )
    first_hit = next(
        (x for x in ((first or {}).get("items") or []) if x.get("symbol") == "600519"),
        {},
    )
    market_cap = snapshot.get("market_cap")
    if market_cap is None:
        market_cap = first_hit.get("market_cap")
    r.check(
        "7b 3-8s 内 quotes 六字段齐（含市值）",
        complete_item is not None
        and market_cap is not None
        and float(market_cap) > 1e12,
        f"fields={{{', '.join(f'{k}={snapshot.get(k)}' for k in QUOTE_FIELDS)}}} "
        f"stale={(last or {}).get('stale')} market_cap={market_cap}",
    )

    # 8. PATCH 重命名 + 设默认唯一
    code, payload, text = req(
        "PATCH",
        f"/api/watchlist/groups/{test_gid}",
        token=token,
        body={"name": "测试组-改"},
    )
    r.check(
        "8a PATCH 重命名成功",
        code == 200 and payload.get("name") == "测试组-改",
        f"HTTP {code} name={payload.get('name') if isinstance(payload, dict) else None}",
    )
    code, payload, text = req(
        "PATCH",
        f"/api/watchlist/groups/{test_gid}",
        token=token,
        body={"is_default": True},
    )
    code2, groups_payload, _ = req("GET", "/api/watchlist/groups", token=token)
    groups = (groups_payload or {}).get("groups") if isinstance(groups_payload, dict) else []
    defaults = [g for g in groups if g.get("is_default")]
    r.check(
        "8b PATCH is_default=true 后默认唯一且指向测试组",
        code == 200
        and code2 == 200
        and len(defaults) == 1
        and defaults[0].get("id") == test_gid,
        f"PATCH HTTP {code}; defaults={[(g.get('id'), g.get('name'), g.get('is_default')) for g in groups]}",
    )
    # 恢复原默认，才能删「测试组」（否则它已是默认，DELETE 会 403）
    if default_id is not None:
        req(
            "PATCH",
            f"/api/watchlist/groups/{default_id}",
            token=token,
            body={"is_default": True},
        )

    # 9. DELETE 默认 403；DELETE 测试组 204 + 级联
    code, payload, text = req(
        "DELETE", f"/api/watchlist/groups/{default_id}", token=token
    )
    r.check(
        "9a DELETE 默认组 → 403 默认分组不可删除",
        code == 403 and "默认分组不可删除" in (text or ""),
        f"HTTP {code} detail={detail_text(payload)}",
    )
    code, payload, text = req(
        "DELETE", f"/api/watchlist/groups/{test_gid}", token=token
    )
    code2, listed, _ = req(
        "GET", f"/api/watchlist?group_id={test_gid}", token=token
    )
    r.check(
        "9b DELETE 测试组 → 204 且 items 级联消失",
        code == 204 and code2 == 404,
        f"DELETE HTTP {code}; GET group HTTP {code2} detail={detail_text(listed)}",
    )

    # 10. 自动化 W6
    code, payload, text = req(
        "POST",
        "/api/automations",
        token=token,
        body={
            "name": "盘前自选股解读",
            "description": "e2e W6 自选股解读",
            "task_type": "W6_SCHEDULED_REPORT",
            "schedule_type": "daily",
            "schedule_value": "08:30",
            "symbols": ["600519"],
            "enabled": True,
        },
    )
    auto_id = payload.get("id") if isinstance(payload, dict) else None
    r.check(
        "10a POST /api/automations W6 → 201/200",
        code in (200, 201)
        and payload.get("task_type") == "W6_SCHEDULED_REPORT"
        and payload.get("schedule_type") == "daily"
        and payload.get("schedule_value") == "08:30",
        f"HTTP {code} id={auto_id}",
    )
    code, payload, text = req("GET", "/api/automations", token=token)
    listed_ok = isinstance(payload, list) and any(
        x.get("id") == auto_id for x in payload
    )
    r.check(
        "10b GET /api/automations 含该任务",
        code == 200 and listed_ok,
        f"HTTP {code} ids={[x.get('id') for x in (payload or [])] if isinstance(payload, list) else text[:160]}",
    )
    if listed_ok and isinstance(payload, list):
        found = next(x for x in payload if x.get("id") == auto_id)
        r.check(
            "10b2 GET 列表含 prompt 字段",
            "prompt" in found,
            f"keys={list(found.keys())}",
        )

    code, payload, text = req("GET", "/api/automations/templates", token=token)
    t_items = payload.get("items") if isinstance(payload, dict) else None
    r.check(
        "10c GET /api/automations/templates 六套四段 prompt",
        code == 200
        and isinstance(t_items, list)
        and len(t_items) == 6
        and all("prompt" in x and "目标" in (x.get("prompt") or "") for x in t_items),
        f"HTTP {code} n={len(t_items) if isinstance(t_items, list) else text[:120]}",
    )

    code, payload, text = req("GET", "/api/automations/runs?limit=5", token=token)
    r.check(
        "10d GET /api/automations/runs 分页结构",
        code == 200
        and isinstance(payload, dict)
        and isinstance(payload.get("runs"), list)
        and "total" in payload,
        f"HTTP {code} keys={list(payload) if isinstance(payload, dict) else text[:120]}",
    )

    if auto_id is not None:
        code, payload, text = req(
            "PATCH",
            f"/api/automations/{auto_id}",
            token=token,
            body={"prompt": "## 目标\ne2e prompt\n## 任务内容\nstep\n## 自检方式\ncheck\n## 输出约束\nmd"},
        )
        r.check(
            "10e PATCH prompt 回写全文",
            code == 200 and (payload.get("prompt") or "").startswith("## 目标"),
            f"HTTP {code} prompt_len={len(payload.get('prompt') or '')}",
        )

    # 11. 清理自动化
    if auto_id is not None:
        code, payload, text = req(
            "DELETE", f"/api/automations/{auto_id}", token=token
        )
        r.check(
            "11 DELETE 自动化 → 204",
            code == 204,
            f"HTTP {code}",
        )
    else:
        r.check("11 DELETE 自动化 → 204", False, "无 automation id")

    print(f"CLEANUP: 无 DELETE /api/auth/me，残留用户名={username}")
    return r.summary()


if __name__ == "__main__":
    sys.exit(main())
