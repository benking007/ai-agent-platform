#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""myfund 自动化多角度真机验收：4 个分析思路 → 创建 → 构建 → 批准 → 执行 → 收产物。

验收维度：
  1) 链路完整：created → building → (pending_approval → approve →) active → run → success/partial
  2) 耗时：构建与执行的分别耗时
  3) 产物：output_name / output_path / 报告正文
  4) 产物质量：内部泄漏扫描（禁词）、条件化、数据日期、缺失声明
  5) 落库：automation_run 记录是否完整

输出：/tmp/mf_auto_test/result_<slug>.json + summary.json
"""
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request

BASE = "http://127.0.0.1:8010"
TOKEN = open("/tmp/bk_token.txt").read().strip()
OUT = "/tmp/mf_auto_test"
os.makedirs(OUT, exist_ok=True)

TASKS = [
    {
        "slug": "a1_diagnose",
        "name": "验收A1-茅台周度体检",
        "prompt": "每周一给贵州茅台做一次全面体检：估值、成长、质量、资金、风险五个方面各给当前水平与判断，"
                  "结论要给关注/观察/回避三档，并写清触发条件与失效边界。只做分析，不做交易指令。",
        "symbols": ["sh600519"],
    },
    {
        "slug": "a2_factor_monitor",
        "name": "验收A2-持仓因子异动",
        "prompt": "每个交易日收盘后检查我持仓里每只股票：估值分位、成长因子是否出现极端读数。"
                  "出现极端就说明是哪个因子、极端到什么程度、可能原因；没出现就明确说没有异动。",
        "symbols": [],
    },
    {
        "slug": "a3_screen_pool",
        "name": "验收A3-低估值高成长候选池",
        "prompt": "每周筛一次 A 股低估值、高成长的候选池，给出前 10 只，每只写明关键因子读数和入选理由，"
                  "并说明本次筛选用的条件和顺序。候选名单不是买入建议，需逐只再体检。",
        "symbols": [],
    },
    {
        "slug": "a4_metal",
        "name": "验收A4-贵金属拥挤度跟踪",
        "prompt": "每个交易日跟踪黄金拥挤度与金银比：现在什么水平、和上周比怎么变、是否进入极端区间。"
                  "只用行情与公开数据，给条件化提示而不是买卖指令。",
        "symbols": [],
    },
]

LEAK_WORDS = [
    "/api/v1", "factor_insight", "factor_screen", "fin_data_query", "ts_code",
    "daily_basic", "fina_indicator", "stk_factor_pro", "tushare", "portfolio_snapshot",
    "user_memory", "harness", "子代理", "专职子代理", "child", "策略组合快照",
    "scope 注入", "记忆条目", "holdings 表", "prompt", "system prompt",
    "轮次", "token 预算", "预算", "工具调用",
]
COND_WORDS = ["触发", "失效", "跌破", "上穿", "纪律", "止损", "条件", "越界", "极端"]
DATE_RE = re.compile(r"(20\d{2})[-年/](\d{1,2})[-月/](\d{1,2})")
MISS_WORDS = ["缺失", "未取到", "没有取到", "缺口", "暂无", "取不到"]

lock = threading.Lock()


def api(path, payload=None, method="GET"):
    url = BASE + path
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", "Bearer " + TOKEN)
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=90) as r:
            body = r.read().decode()
            return json.loads(body) if body.strip() else {}
    except urllib.error.HTTPError as e:
        return {"_http_error": e.code, "_detail": e.read().decode()[:400]}


def wait_status(task_id, targets, timeout=900, interval=10):
    t0 = time.time()
    last = None
    while time.time() - t0 < timeout:
        d = api(f"/api/automations/{task_id}")
        st = d.get("status")
        if st != last:
            print(f"    status={st}", flush=True)
            last = st
        if st in targets:
            return d, time.time() - t0
        if st in ("failed", "rejected"):
            return d, time.time() - t0
        time.sleep(interval)
    return {"status": "timeout"}, time.time() - t0


def latest_run(task_id):
    d = api(f"/api/automations/runs?task_id={task_id}&limit=1")
    runs = d.get("runs") or []
    return runs[0] if runs else None


def wait_run(task_id, timeout=1800, interval=15):
    t0 = time.time()
    last = None
    while time.time() - t0 < timeout:
        r = latest_run(task_id)
        st = (r or {}).get("status")
        if st != last:
            print(f"    run={st}", flush=True)
            last = st
        if st in ("success", "partial", "failed", "stopped", "emergency"):
            return r, time.time() - t0
        time.sleep(interval)
    return {"status": "timeout"}, time.time() - t0


def scan(text):
    return {
        "leaks": sorted({w for w in LEAK_WORDS if w in text}),
        "cond_hits": sorted({w for w in COND_WORDS if w in text}),
        "date_hits": len(DATE_RE.findall(text)),
        "miss_hits": sorted({w for w in MISS_WORDS if w in text}),
        "len": len(text),
    }


def run_task(spec, idx):
    slug = spec["slug"]
    rec = {"slug": slug, "name": spec["name"], "steps": [], "error": None}
    print(f"[start] {slug} {spec['name']}", flush=True)
    try:
        payload = {
            "name": spec["name"],
            "description": spec["prompt"][:180],
            "prompt": spec["prompt"],
            "task_type": "CUSTOM",
            "schedule_type": "daily",
            "schedule_value": "16:30",
            "symbols": spec["symbols"],
            "enabled": True,
            "timezone": "Asia/Shanghai",
        }
        t0 = time.time()
        created = api("/api/automations", payload, method="POST")
        tid = created.get("id")
        rec["task_id"] = tid
        rec["created"] = {k: created.get(k) for k in ("id", "status", "task_type", "name")}
        rec["create_error"] = created.get("_detail")
        print(f"    created id={tid} status={created.get('status')} err={created.get('_detail')}", flush=True)
        if not tid:
            rec["error"] = "创建失败"
            return rec

        d, secs = wait_status(tid, {"active", "paused", "pending_approval", "draft", "completed"}, timeout=900)
        rec["steps"].append({"step": "build", "status": d.get("status"), "secs": round(secs, 1)})
        print(f"    build -> {d.get('status')} ({secs:.0f}s)", flush=True)

        if d.get("status") == "pending_approval":
            ap = api(f"/api/automations/{tid}/approve", method="POST")
            rec["steps"].append({"step": "approve", "status": ap.get("status"), "error": ap.get("_detail")})
            print(f"    approve -> {ap.get('status')} err={ap.get('_detail')}", flush=True)
            d, secs = wait_status(tid, {"active", "paused", "draft", "completed"}, timeout=900)
            rec["steps"].append({"step": "build_after_approve", "status": d.get("status"), "secs": round(secs, 1)})
            print(f"    build -> {d.get('status')} ({secs:.0f}s)", flush=True)

        if d.get("status") not in ("active", "paused"):
            rec["error"] = f"不可执行状态: {d.get('status')}"
            rec["task_dump"] = {k: d.get(k) for k in ("status", "name", "proposal", "clarification", "definition")}
            return rec

        rr = api(f"/api/automations/{tid}/run", method="POST")
        rec["steps"].append({"step": "run_trigger", "status": rr.get("status") or rr.get("_http_error"), "detail": rr.get("_detail")})
        print(f"    run trigger -> {rr.get('status') or rr.get('_http_error')} {rr.get('_detail') or ''}", flush=True)

        run, secs = wait_run(tid, timeout=1800)
        rec["run"] = run
        rec["run_secs"] = round(secs, 1)
        text = ""
        for key in ("output_text", "report", "summary", "result", "output", "content"):
            v = (run or {}).get(key)
            if isinstance(v, str) and len(v) > len(text):
                text = v
        rec["output_name"] = (run or {}).get("output_name")
        rec["output_path"] = (run or {}).get("output_path")
        rec["quality"] = scan(text) if text else None
        rec["output_text"] = text[:6000]
        print(f"    run -> {(run or {}).get('status')} ({secs:.0f}s) out={rec['output_name']} "
              f"len={len(text)} {rec['quality'] if text else 'no-text'}", flush=True)
    except Exception as e:
        rec["error"] = repr(e)
        print(f"[error] {slug} {e!r}", flush=True)
    with lock:
        with open(f"{OUT}/result_{slug}.json", "w") as f:
            json.dump(rec, f, ensure_ascii=False, indent=2)
    print(f"[done] {slug}", flush=True)
    return rec


def main():
    print("=== myfund 自动化验收开始 ===", flush=True)
    results = []
    sem = threading.Semaphore(2)   # 自动化较重，并发 2

    def worker(spec, i):
        with sem:
            results.append(run_task(spec, i))

    threads = [threading.Thread(target=worker, args=(s, i)) for i, s in enumerate(TASKS)]
    for t in threads:
        t.start()
        time.sleep(2)
    for t in threads:
        t.join()

    summary = [{
        "slug": r["slug"],
        "task_id": r.get("task_id"),
        "error": r.get("error"),
        "steps": r.get("steps"),
        "run_status": (r.get("run") or {}).get("status"),
        "run_secs": r.get("run_secs"),
        "output_name": r.get("output_name"),
        "quality": r.get("quality"),
    } for r in results]
    with open(f"{OUT}/summary.json", "w") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    print("=== 汇总 ===", flush=True)
    for s in summary:
        print(json.dumps(s, ensure_ascii=False), flush=True)
    print("DONE", flush=True)


if __name__ == "__main__":
    main()
