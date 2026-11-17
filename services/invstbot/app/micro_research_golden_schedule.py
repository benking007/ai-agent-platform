"""Scheduled golden regression run: record the outcome and alert operators.

    python -m app.micro_research_golden_schedule   # run by deploy/micro-golden.timer

Every run writes ``<micro workspace>/golden/latest.json`` and appends to
``history.jsonl``; the admin health endpoint reads the latest record. When
``MYBOT_MICRO_GOLDEN_ALERT_WEBHOOK`` is set, a failing run (regression, browser
unavailable, crash) posts an alert, and the first passing run after a failure
posts a recovery. Feishu and DingTalk robot URLs get their native text payload;
any other URL receives ``{"text": ...}``.
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlparse

logger = logging.getLogger(__name__)

HISTORY_LIMIT = 90
STALE_AFTER = timedelta(hours=36)
FAILING = frozenset({"regression", "browser_unavailable", "error"})


def _dir() -> Path:
    from .micro_research_store import _workspace_base
    return _workspace_base() / "golden"


def _now() -> datetime:
    return datetime.now(timezone.utc)


def last_result() -> dict | None:
    path = _dir() / "latest.json"
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    try:
        finished = datetime.fromisoformat(record["finished_at"])
    except (KeyError, TypeError, ValueError):
        return None
    record["stale"] = _now() - finished > STALE_AFTER
    return record


def record_result(record: dict) -> None:
    folder = _dir()
    folder.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False, separators=(",", ":"))
    history = folder / "history.jsonl"
    try:
        lines = history.read_text(encoding="utf-8").splitlines()[-(HISTORY_LIMIT - 1):]
    except OSError:
        lines = []
    history.write_text("\n".join([*lines, line]) + "\n", encoding="utf-8")
    tmp = folder / "latest.json.tmp"
    tmp.write_text(line, encoding="utf-8")
    tmp.replace(folder / "latest.json")


def alert_text(record: dict, previous: dict | None) -> str | None:
    status = record["status"]
    if status not in FAILING:
        if previous and previous.get("status") in FAILING:
            return f"[InvstBot 微投研金样] 已恢复：{record['cases']} 个样本全部符合预期。"
        return None
    head = {"regression": "回归失败", "browser_unavailable": "浏览器不可用，未能运行",
            "error": "运行异常"}[status]
    lines = [f"[InvstBot 微投研金样] {head}"]
    if record.get("regressions"):
        lines.append("失配样本：" + "、".join(record["regressions"]))
    if record.get("detail"):
        lines.append(str(record["detail"])[:500])
    lines.append("复现：cd services/invstbot && python -m app.micro_research_golden")
    return "\n".join(lines)


def _payload(url: str, text: str) -> dict:
    host = (urlparse(url).hostname or "").lower()
    if host.endswith("feishu.cn") or host.endswith("larksuite.com"):
        return {"msg_type": "text", "content": {"text": text}}
    if host.endswith("dingtalk.com"):
        return {"msgtype": "text", "text": {"content": text}}
    return {"text": text}


def send_alert(text: str, url: str | None = None) -> bool:
    url = (url if url is not None else os.getenv("MYBOT_MICRO_GOLDEN_ALERT_WEBHOOK", "")).strip()
    if not url:
        return False
    import httpx
    try:
        response = httpx.post(url, json=_payload(url, text), timeout=10.0)
        response.raise_for_status()
        return True
    except httpx.HTTPError as exc:
        logger.warning("micro golden alert delivery failed error_type=%s", type(exc).__name__)
        return False


async def run_scheduled() -> dict:
    from .micro_research_golden import run_all
    from .micro_research_validation import browser_preflight

    started = _now()
    record = {"started_at": started.isoformat(), "status": "error", "cases": 0, "regressions": [],
              "undecided": [], "duration_ms": 0, "detail": ""}
    try:
        preflight = await asyncio.to_thread(browser_preflight)
        if not preflight["ok"]:
            record.update(status="browser_unavailable", detail=str(preflight.get("reason") or ""))
        else:
            report = await run_all(browser=True)
            record.update(status="passed" if report["ok"] else "regression", cases=report["cases"],
                          regressions=report["regressions"], undecided=report["undecided"],
                          duration_ms=report["duration_ms"])
            if report["regressions"]:
                failed = {row["id"]: row for row in report["results"] if row["matched"] is False}
                record["detail"] = "; ".join(
                    f"{case_id}: 期望 {row['expected']['outcome']}"
                    f"{'@' + row['expected']['stage'] if row['expected'].get('stage') else ''}，"
                    f"实际 {row['outcome']}{'@' + row['failed_stage'] if row['failed_stage'] else ''}"
                    for case_id, row in failed.items())
    except Exception as exc:  # noqa: BLE001 - a crash is itself the alert
        record.update(status="error", detail=f"{type(exc).__name__}: {exc}"[:500])
        logger.error("micro golden scheduled run crashed\n%s", traceback.format_exc())
    record["finished_at"] = _now().isoformat()
    previous = last_result()
    record_result(record)
    text = alert_text(record, previous)
    record["alerted"] = send_alert(text) if text else False
    return record


def main() -> int:
    logging.basicConfig(level=logging.INFO)
    record = asyncio.run(run_scheduled())
    print(json.dumps(record, ensure_ascii=False))
    return {"passed": 0, "regression": 1, "browser_unavailable": 2}.get(record["status"], 3)


if __name__ == "__main__":
    sys.exit(main())
