#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""第二轮自动化验收整套复跑（任务 91-94），用于拿干净的修复后基线。

对每个任务：触发 manual run → 轮询到终态 → 取产物正文 → 出质量扫描。
输出：/tmp/mf_auto_rerun/run_<task>.json + summary.json
"""
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

BASE = "http://127.0.0.1:8010"
TOKEN = open("/tmp/bk_token.txt").read().strip()
OUT = "/tmp/mf_auto_rerun"
os.makedirs(OUT, exist_ok=True)

TASKS = [
    (91, "a1_diagnose", "茅台周度体检"),
    (92, "a2_factor_monitor", "持仓因子异动"),
    (93, "a3_screen_pool", "低估值高成长候选池"),
    (94, "a4_metal", "贵金属拥挤度跟踪"),
]

LEAK_WORDS = [
    "/api/", "ts_code", "Tushare", "tushare", "快照", "父任务", "子任务",
    "数据计划", "预取", "data_plan", "kline.enabled", "harness", "子代理",
    "轮次", "预算", "token", "维度代号", "端点", "result.json", "gap:",
]
COND_WORDS = ["触发", "失效", "跌破", "越界", "极端", "纪律", "条件", "阈值"]
DATE_RE = re.compile(r"20\d{2}[-年/]\d{1,2}[-月/]\d{1,2}")
MISS_WORDS = ["缺失", "未取到", "缺口", "取不到", "暂无", "暂不能确认"]
# 维度代号：行首或加粗标签前的单个字母（排除 A 股 / H 股 / 美股 等市场写法）
DIM_CODE_RE = re.compile(r"(?m)(?:^|\*\*|^#{1,6}\s)\s*[A-L]\d?\s*(?!股|美|港|债|基|银|黄)[\u4e00-\u9fff]")

lock = threading.Lock()


def api(path, payload=None, method="GET", timeout=120):
    url = BASE + path
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", "Bearer " + TOKEN)
    req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read().decode()
            return json.loads(body) if body.strip() else {}
    except urllib.error.HTTPError as e:
        return {"_http_error": e.code, "_detail": e.read().decode()[:200]}


def scan(text):
    return {
        "len": len(text),
        "leaks": sorted({w for w in LEAK_WORDS if w in text}),
        "cond_hits": sorted({w for w in COND_WORDS if w in text}),
        "date_hits": len(DATE_RE.findall(text)),
        "miss_hits": sorted({w for w in MISS_WORDS if w in text}),
        "dim_codes": len(DIM_CODE_RE.findall(text)),
    }


def rerun(task_id, slug, label, retries=6):
    rec = {"task_id": task_id, "slug": slug, "label": label}
    print(f"[start] {task_id} {label}", flush=True)
    triggered = None
    for _ in range(retries):
        r = api(f"/api/automations/{task_id}/run", method="POST")
        if r.get("status") == "running":
            triggered = "running"
            break
        print(f"    trigger retry: {r.get('_http_error')} {r.get('_detail') or ''}", flush=True)
        time.sleep(20)
    rec["trigger"] = triggered
    if triggered != "running":
        rec["error"] = "无法触发"
        return rec

    t0 = time.time()
    run = None
    last = None
    while time.time() - t0 < 1500:
        time.sleep(12)
        runs = api(f"/api/automations/runs?task_id={task_id}&limit=1").get("runs") or []
        st = (runs[0] or {}).get("status") if runs else None
        if st != last:
            print(f"    [{int(time.time()-t0)}s] {st}", flush=True)
            last = st
        if st in ("success", "partial", "failed", "stopped", "emergency"):
            run = runs[0]
            break
    rec["seconds"] = round(time.time() - t0, 1)
    if not run:
        rec["error"] = "超时未终态"
        return rec
    rec["run"] = {k: run.get(k) for k in (
        "id", "status", "output_name", "outcome_status", "report_quality_score",
        "report_quality_band", "warning", "error", "trigger",
    )}
    name = run.get("output_name")
    rec["output_name"] = name
    if name:
        d = api("/api/artifacts/read?path=" + urllib.parse.quote(name))
        text = d.get("content") or ""
        rec["quality"] = scan(text)
        rec["body_head"] = text[:600]
        rec["body"] = text
    print(f"    -> {run.get('status')} {rec['seconds']}s score={run.get('report_quality_score')} "
          f"{rec.get('quality')}", flush=True)
    with lock:
        with open(f"{OUT}/run_{task_id}.json", "w") as f:
            json.dump(rec, f, ensure_ascii=False, indent=2)
    return rec


def main():
    print("=== 第二轮整套复跑开始 ===", flush=True)
    results = []
    sem = threading.Semaphore(2)

    def worker(t):
        with sem:
            results.append(rerun(*t))

    threads = [threading.Thread(target=worker, args=(t,)) for t in TASKS]
    for th in threads:
        th.start()
        time.sleep(2)
    for th in threads:
        th.join()

    summary = []
    for r in results:
        summary.append({
            "task_id": r.get("task_id"),
            "label": r.get("label"),
            "run_status": (r.get("run") or {}).get("status"),
            "seconds": r.get("seconds"),
            "score": (r.get("run") or {}).get("report_quality_score"),
            "band": (r.get("run") or {}).get("report_quality_band"),
            "output_name": r.get("output_name"),
            "quality": r.get("quality"),
            "error": r.get("error"),
        })
    with open(f"{OUT}/summary.json", "w") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    print("=== 汇总 ===", flush=True)
    for s in summary:
        print(json.dumps(s, ensure_ascii=False), flush=True)
    print("DONE", flush=True)


if __name__ == "__main__":
    main()
