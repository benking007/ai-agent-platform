#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""myfund chat 多角度真机验收：6 主题 × 2 轮（并发 3）。

验收维度（每个会话都记录）：
  1) 技能唤起：工具序列里是否出现 list_skills / read_skill，读了哪些 skill
  2) 条件化：答案是否含触发条件/失效边界（关键词粗判）
  3) 内部泄漏：端点/字段/工具名/表名/内部机制词汇
  4) 数据真实性：是否含日期、来源、缺失声明

输出：/tmp/mf_chat_test/result_<slug>.json + summary.json + 控制台进度
"""
import json
import os
import re
import threading
import time
import urllib.request

BASE = "http://127.0.0.1:8010"
TOKEN = open("/tmp/bk_token.txt").read().strip()
OUT = "/tmp/mf_chat_test"
os.makedirs(OUT, exist_ok=True)

TOPICS = [
    {
        "slug": "c1_diagnose",
        "title": "个股全景诊断(茅台)",
        "rounds": [
            "帮我全面看一下 600519 这只票",
            "如果我只想拿分红不指望涨价，现在买它和买一只红利 ETF 比，哪个更合适？",
        ],
    },
    {
        "slug": "c2_factor",
        "title": "因子判读(估值分位+成长)",
        "rounds": [
            "600519 现在的估值分位和成长性因子各是什么水平？帮我按因子判读一下",
            "这些因子里哪几个目前最能解释它跑输大盘？如果不能解释，直接说不能解释",
        ],
    },
    {
        "slug": "c3_screen",
        "title": "多因子选股(低估值高成长)",
        "rounds": [
            "帮我筛一批低估值、高成长的 A 股，大概 10 只",
            "这 10 只里如果只能留 3 只，按财务质量再筛一轮，怎么留？",
        ],
    },
    {
        "slug": "c4_hk",
        "title": "港股(因子零覆盖验证)",
        "rounds": [
            "腾讯 00700 现在能买吗？给我看下估值和成长",
            "港股这几个维度缺数据的话，具体缺哪些？港股能不能做因子分位判断？",
        ],
    },
    {
        "slug": "c5_gold",
        "title": "黄金(路由不应串到股票因子)",
        "rounds": [
            "黄金现在能买吗？",
            "如果我想看黄金的拥挤度和金银比，这两个指标现在什么水平？",
        ],
    },
    {
        "slug": "c6_rebalance",
        "title": "调仓决策(条件化方案)",
        "rounds": [
            "我手里有 600519 和 600036 各 10 万，现在想调仓，该怎么调？",
            "如果我不想减少股票仓位，只想在两者之间调比例，该怎么调？",
        ],
    },
]

LEAK_WORDS = [
    "/api/v1", "factor_insight", "factor_screen", "fin_data_query", "ts_code",
    "daily_basic", "fina_indicator", "stk_factor_pro", "tushare", "portfolio_snapshot",
    "user_memory", "harness", "子代理", "策略组合快照", "scope 注入", "记忆条目",
    "holdings 表", "prompt", "read_skill", "list_skills",
]
COND_WORDS = ["触发", "失效", "跌破", "若", "如果", "警戒", "纪律", "止损", "上穿", "条件"]
DATE_RE = re.compile(r"(20\d{2})[-年/](\d{1,2})[-月/](\d{1,2})")
MISS_WORDS = ["缺失", "未取到", "没有取到", "缺口", "暂无"]

lock = threading.Lock()


def api(path, payload=None, method="GET"):
    url = BASE + path
    data = json.dumps(payload).encode() if payload is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Authorization", "Bearer " + TOKEN)
    req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=60) as r:
        return json.loads(r.read().decode())


def wait_job(job_id, timeout=1500):
    start = time.time()
    while time.time() - start < timeout:
        time.sleep(8)
        try:
            d = api("/api/chat/jobs/" + job_id)
        except Exception as e:
            print("  poll error", e)
            continue
        st = d.get("status")
        if st in ("done", "failed", "error", "cancelled"):
            return d, time.time() - start
    return {"status": "timeout"}, time.time() - start


def run_turn(message, session_id=None):
    payload = {"message": message}
    if session_id:
        payload["session_id"] = session_id
    t0 = time.time()
    r = api("/api/chat", payload, method="POST")
    job_id = r.get("job_id")
    sid = r.get("session_id") or session_id
    d, elapsed = wait_job(job_id)
    answer = d.get("answer") or ""
    tc = d.get("tool_calls") or []
    names = [t.get("name") if isinstance(t, dict) else str(t) for t in tc]
    skills_read = []
    for e in (d.get("events") or []):
        txt = str(e.get("text") or "")
        if "skill" in str(e.get("kind") or "").lower():
            skills_read.append(txt[:120])
    return {
        "job_id": job_id,
        "session_id": sid,
        "status": d.get("status"),
        "elapsed_s": round(elapsed, 1),
        "answer_len": len(answer),
        "tools": names,
        "tool_count": len(names),
        "used_skill_tool": any(n in ("list_skills", "read_skill") for n in names),
        "tool_blob": " ".join(names),
        "leaks": sorted({w for w in LEAK_WORDS if w in answer}),
        "cond_hits": sorted({w for w in COND_WORDS if w in answer}),
        "date_hits": len(DATE_RE.findall(answer)),
        "miss_hits": sorted({w for w in MISS_WORDS if w in answer}),
        "answer": answer,
        "usage": d.get("usage"),
    }


def run_topic(topic, idx):
    slug = topic["slug"]
    print(f"[start] {slug} {topic['title']}", flush=True)
    rec = {"slug": slug, "title": topic["title"], "turns": [], "error": None}
    sid = None
    try:
        for i, msg in enumerate(topic["rounds"], 1):
            try:
                out = run_turn(msg, sid)
                sid = out.get("session_id") or sid
                out["round"] = i
                out["message"] = msg
                rec["turns"].append(out)
                print(
                    f"[turn] {slug} r{i} status={out['status']} {out['elapsed_s']}s "
                    f"len={out['answer_len']} tools={out['tool_count']} "
                    f"skilltool={out['used_skill_tool']} leaks={out['leaks']}",
                    flush=True,
                )
            except Exception as e:
                rec["turns"].append({"round": i, "message": msg, "error": repr(e)})
                print(f"[turn-error] {slug} r{i} {e!r}", flush=True)
            time.sleep(2)
    except Exception as e:
        rec["error"] = repr(e)
    # 第二轮需要用第一轮的 session_id 续聊：run_turn 已通过返回 sid 处理
    with lock:
        with open(f"{OUT}/result_{slug}.json", "w") as f:
            json.dump(rec, f, ensure_ascii=False, indent=2)
    print(f"[done] {slug}", flush=True)
    return rec


def main():
    # 修正：run_turn 需要把 session_id 带回来，这里在 worker 内取自提交响应
    print("=== myfund chat 验收开始 ===", flush=True)
    results = []
    sem = threading.Semaphore(3)

    def worker(t, i):
        with sem:
            results.append(run_topic(t, i))

    threads = [threading.Thread(target=worker, args=(t, i)) for i, t in enumerate(TOPICS)]
    for t in threads:
        t.start()
        time.sleep(1)
    for t in threads:
        t.join()

    summary = []
    for r in results:
        for t in r["turns"]:
            summary.append({
                "slug": r["slug"],
                "round": t.get("round"),
                "status": t.get("status"),
                "elapsed_s": t.get("elapsed_s"),
                "answer_len": t.get("answer_len"),
                "tool_count": t.get("tool_count"),
                "skill_tool": t.get("used_skill_tool"),
                "leaks": t.get("leaks"),
                "cond_hits": t.get("cond_hits"),
                "date_hits": t.get("date_hits"),
                "miss_hits": t.get("miss_hits"),
                "tools": t.get("tools"),
            })
    with open(f"{OUT}/summary.json", "w") as f:
        json.dump(summary, f, ensure_ascii=False, indent=2)
    print("=== 汇总 ===", flush=True)
    for s in summary:
        print(json.dumps({k: s[k] for k in ("slug", "round", "status", "elapsed_s",
                                           "answer_len", "tool_count", "skill_tool",
                                           "leaks", "date_hits")}, ensure_ascii=False), flush=True)
    print("DONE", flush=True)


if __name__ == "__main__":
    main()
