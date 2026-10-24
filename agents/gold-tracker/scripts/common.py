#!/usr/bin/env python3
"""Common utilities for stock-tracker scripts.

Vendor-copied from portfolio-tracker/scripts/common.py (subset).
Keep this lean — only what portfolio_view / dispatch / morning_brief_v2 need.

Three pillars:
  - query_fin_data(path, params): HTTP GET against local fin-data
  - call_llm(prompt): claude CLI first, fallback to codex exec
  - send_mail(to, subject, body_md): SMTP via ai-agent-platform/lib/email_sender.py
  - push_dingtalk(title, body_md): DingTalk markdown robot
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

# ---- Configuration ----
FIN_DATA_BASE_URL = os.environ.get("FIN_DATA_BASE_URL", "http://localhost:8000")
CLAUDE_TIMEOUT = int(os.environ.get("ST_CLAUDE_TIMEOUT", "300"))
CODEX_TIMEOUT = int(os.environ.get("ST_CODEX_TIMEOUT", "300"))
HTTP_TIMEOUT = int(os.environ.get("ST_HTTP_TIMEOUT", "30"))

# Make email_sender importable
_EMAIL_LIB_DIR = "/root/workspace/ai-agent-platform/lib"
if _EMAIL_LIB_DIR not in sys.path:
    sys.path.insert(0, _EMAIL_LIB_DIR)


# ---- fin-data HTTP helper ----
def query_fin_data(path: str, params: dict[str, Any] | None = None) -> dict:
    qs = ""
    if params:
        qs = "?" + urlencode({k: v for k, v in params.items() if v is not None})
    url = f"{FIN_DATA_BASE_URL.rstrip('/')}{path}{qs}"
    try:
        result = subprocess.run(
            ["curl", "-sS", "--max-time", str(HTTP_TIMEOUT), url],
            capture_output=True,
            text=True,
            timeout=HTTP_TIMEOUT + 5,
        )
    except subprocess.TimeoutExpired as exc:
        raise RuntimeError(f"fin-data timeout {HTTP_TIMEOUT}s url={url}") from exc
    if result.returncode != 0:
        raise RuntimeError(
            f"fin-data curl rc={result.returncode} url={url} stderr={result.stderr!r}"
        )
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        head = result.stdout[:200]
        raise RuntimeError(f"fin-data json parse failed url={url} head={head!r}") from exc


# ---- LLM helper ----
def _run_claude(prompt: str, model: str = "opus") -> tuple[bool, str, str, float]:
    cmd = ["claude", "-p", "--model", model, "--print", "--output-format", "text"]
    t0 = time.time()
    try:
        result = subprocess.run(
            cmd, input=prompt, capture_output=True, text=True, timeout=CLAUDE_TIMEOUT,
        )
    except subprocess.TimeoutExpired as exc:
        return False, "", f"TIMEOUT after {CLAUDE_TIMEOUT}s: {exc}", time.time() - t0
    elapsed = time.time() - t0
    if result.returncode != 0:
        return False, result.stdout, result.stderr, elapsed
    if not result.stdout.strip():
        return False, result.stdout, result.stderr or "empty stdout", elapsed
    return True, result.stdout, result.stderr, elapsed


def _run_codex(prompt: str) -> tuple[bool, str, str, float]:
    cmd = ["codex", "exec", "--skip-git-repo-check", "-"]
    t0 = time.time()
    try:
        result = subprocess.run(
            cmd, input=prompt, capture_output=True, text=True, timeout=CODEX_TIMEOUT, cwd="/tmp",
        )
    except subprocess.TimeoutExpired as exc:
        return False, "", f"TIMEOUT after {CODEX_TIMEOUT}s: {exc}", time.time() - t0
    elapsed = time.time() - t0
    if result.returncode != 0:
        return False, result.stdout, result.stderr, elapsed
    if not result.stdout.strip():
        return False, result.stdout, result.stderr or "empty stdout", elapsed
    return True, result.stdout, result.stderr, elapsed


def call_llm(prompt: str, max_attempts: int = 2) -> dict:
    """Call LLM with codex first (claude unavailable 2026-06-29).

    Returns: {ok, backend, content, elapsed, attempts, stderr}
    """
    attempts = []

    # Attempt 1: codex (primary)
    ok, stdout, stderr, elapsed = _run_codex(prompt)
    attempts.append({"backend": "codex", "ok": ok, "elapsed": elapsed, "stderr_head": stderr[:200]})
    if ok:
        return {
            "ok": True,
            "backend": "codex",
            "content": stdout.strip(),
            "elapsed": elapsed,
            "attempts": attempts,
            "stderr": stderr,
        }

    if max_attempts <= 1:
        return {
            "ok": False,
            "backend": "codex",
            "content": stdout,
            "elapsed": elapsed,
            "attempts": attempts,
            "stderr": stderr,
        }

    # Attempt 2: claude (fallback, currently unavailable)
    ok2, stdout2, stderr2, elapsed2 = _run_claude(prompt)
    attempts.append({"backend": "claude", "ok": ok2, "elapsed": elapsed2, "stderr_head": stderr2[:200]})
    if ok2:
        return {
            "ok": True,
            "backend": "claude",
            "content": stdout2.strip(),
            "elapsed": elapsed2,
            "attempts": attempts,
            "stderr": stderr2,
        }

    return {
        "ok": False,
        "backend": "codex",
        "content": stdout2,
        "elapsed": elapsed2,
        "attempts": attempts,
        "stderr": stderr2,
    }

# ---- Mail helper ----
_MAIL_CSS = """
body { font-family: -apple-system, "Segoe UI", "PingFang SC", sans-serif; max-width: 800px; margin: 20px auto; padding: 0 16px; color: #222; line-height: 1.5; }
table { border-collapse: collapse; margin: 12px 0; }
th, td { border: 1px solid #ddd; padding: 6px 12px; }
th { background: #f5f5f5; }
code { background: #f4f4f4; padding: 2px 6px; border-radius: 3px; }
pre { background: #f4f4f4; padding: 12px; overflow-x: auto; }
h1, h2, h3 { color: #1a73e8; }
blockquote { border-left: 3px solid #1a73e8; padding-left: 12px; color: #555; }
.flag-red { color: #d93025; font-weight: bold; }
.flag-yellow { color: #ea8600; font-weight: bold; }
.flag-green { color: #34a853; font-weight: bold; }
"""


def _render_markdown_html(body_md: str, subject: str) -> str | None:
    try:
        import markdown as _md  # type: ignore
    except ImportError:
        return None
    try:
        html_body = _md.markdown(
            body_md,
            extensions=["tables", "fenced_code", "nl2br", "sane_lists"],
            output_format="html5",
        )
    except Exception:  # noqa: BLE001
        return None
    import html as _html
    safe_title = _html.escape(subject or "")
    return (
        "<!DOCTYPE html>\n"
        "<html lang=\"zh-CN\"><head>"
        "<meta charset=\"utf-8\">"
        f"<title>{safe_title}</title>"
        f"<style>{_MAIL_CSS}</style>"
        "</head><body>\n"
        f"{html_body}\n"
        "</body></html>"
    )


def _send_html_mail(
    to: str, subject: str, body_md: str, html_body: str,
    attachments: list[str] | None = None,
) -> dict:
    from email_sender import (  # type: ignore
        SENDER_EMAIL, SENDER_NAME, SMTP_SERVER, SMTP_PORT, _get_password,
    )
    import smtplib
    import ssl as _ssl
    from email import encoders
    from email.header import Header
    from email.mime.base import MIMEBase
    from email.mime.multipart import MIMEMultipart
    from email.mime.text import MIMEText
    from email.utils import formataddr

    password = _get_password()

    msg_root = MIMEMultipart("mixed")
    msg_root["From"] = formataddr(
        (Header(SENDER_NAME, "utf-8").encode(), SENDER_EMAIL)
    )
    msg_root["To"] = to
    msg_root["Subject"] = Header(subject, "utf-8")

    msg_alt = MIMEMultipart("alternative")
    msg_alt.attach(MIMEText(body_md, "plain", "utf-8"))
    msg_alt.attach(MIMEText(html_body, "html", "utf-8"))
    msg_root.attach(msg_alt)

    for fpath in (attachments or []):
        if not os.path.isfile(fpath):
            print(f"[send_mail] attachment missing, skipping: {fpath}", flush=True)
            continue
        with open(fpath, "rb") as f:
            part = MIMEBase("application", "octet-stream")
            part.set_payload(f.read())
        encoders.encode_base64(part)
        part.add_header(
            "Content-Disposition",
            f'attachment; filename="{os.path.basename(fpath)}"',
        )
        msg_root.attach(part)

    ctx = _ssl.create_default_context()
    with smtplib.SMTP_SSL(SMTP_SERVER, SMTP_PORT, context=ctx) as server:
        server.login(SENDER_EMAIL, password)
        server.sendmail(SENDER_EMAIL, to, msg_root.as_string())

    return {
        "ok": True, "to": to, "subject": subject,
        "content_type": "multipart/alternative",
        "html_size": len(html_body),
        "attachments_count": len(attachments or []),
        "simulated": False,
    }


def send_mail(
    to: str, subject: str, body_md: str,
    attachments: list[str] | None = None,
    md_attachment_name: str | None = None,
) -> dict:
    has_pwd = bool(os.environ.get("IMHUB_SMTP_PASS") or os.environ.get("EMAIL_PASSWORD"))
    if not has_pwd:
        print("[send_mail] SIMULATION MODE (no IMHUB_SMTP_PASS / EMAIL_PASSWORD)")
        print(f"[send_mail] To: {to}")
        print(f"[send_mail] Subject: {subject}")
        print(f"[send_mail] Body length: {len(body_md)} chars")
        return {"ok": False, "reason": "no_smtp_credentials", "simulated": True}

    extra_attachments: list[str] = list(attachments or [])
    auto_md_path: str | None = None
    tmp_dir: str | None = None
    if md_attachment_name != "":
        try:
            import tempfile
            fname = (md_attachment_name or "report.md").strip() or "report.md"
            if not fname.lower().endswith(".md"):
                fname += ".md"
            tmp_dir = tempfile.mkdtemp(prefix="st_mail_")
            auto_md_path = os.path.join(tmp_dir, fname)
            with open(auto_md_path, "w", encoding="utf-8") as f:
                f.write(body_md)
            extra_attachments.append(auto_md_path)
        except Exception as exc:  # noqa: BLE001
            print(f"[send_mail] auto md attach skipped: {exc}", flush=True)
            auto_md_path = None
            tmp_dir = None

    try:
        html_body = _render_markdown_html(body_md, subject)
        if html_body:
            try:
                return _send_html_mail(to, subject, body_md, html_body, extra_attachments)
            except Exception as exc:  # noqa: BLE001
                print(f"[send_mail] html path failed → falling back to plain: {exc}", flush=True)

        try:
            from email_sender import send_email_directly  # type: ignore
        except ImportError as exc:
            return {"ok": False, "reason": f"import_email_sender_failed: {exc}"}

        try:
            ok = send_email_directly(subject, body_md, to, attachments=extra_attachments)
            return {
                "ok": bool(ok), "to": to, "subject": subject,
                "content_type": "text/plain", "fallback": True, "simulated": False,
            }
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "reason": f"smtp_exception: {exc}", "simulated": False}
    finally:
        if tmp_dir:
            import shutil
            shutil.rmtree(tmp_dir, ignore_errors=True)


# ---- DingTalk ----
def push_dingtalk(
    title: str, body_md: str, *,
    at_mobiles: list[str] | None = None,
    at_all: bool = False,
    timeout: int = 10,
) -> dict:
    """推送 Markdown 消息到 DingTalk 自定义机器人。

    没配 DINGTALK_WEBHOOK_URL 时返回 {skipped: True}，不报错。
    """
    import base64
    import hashlib
    import hmac
    import time as _t
    import urllib.parse
    import urllib.request

    webhook = os.environ.get("DINGTALK_WEBHOOK_URL", "").strip()
    secret = os.environ.get("DINGTALK_SECRET", "").strip()
    if not webhook:
        return {"ok": False, "skipped": True, "reason": "DINGTALK_WEBHOOK_URL not set"}

    url = webhook
    if secret:
        ts = str(round(_t.time() * 1000))
        string_to_sign = f"{ts}\n{secret}"
        hmac_code = hmac.new(
            secret.encode("utf-8"), string_to_sign.encode("utf-8"),
            digestmod=hashlib.sha256,
        ).digest()
        sign = urllib.parse.quote_plus(base64.b64encode(hmac_code))
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}timestamp={ts}&sign={sign}"

    # DingTalk markdown ≤ ~20000 字节
    body_truncated = body_md if len(body_md.encode("utf-8")) <= 18000 else (
        body_md.encode("utf-8")[:18000].decode("utf-8", errors="ignore")
        + "\n\n... [内容过长已截断，查邮件附件] ..."
    )

    payload: dict = {
        "msgtype": "markdown",
        "markdown": {"title": title[:80], "text": body_truncated},
    }
    if at_mobiles or at_all:
        payload["at"] = {"atMobiles": at_mobiles or [], "isAtAll": bool(at_all)}

    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url, data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                obj = json.loads(raw)
            except Exception:  # noqa: BLE001
                obj = {"raw": raw}
            ok = isinstance(obj, dict) and obj.get("errcode") == 0
            return {"ok": ok, "response": obj}
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "error": str(exc)}


# ---- Date / path helpers ----
def yyyymmdd(date_str: str | None = None) -> str:
    if date_str:
        return date_str.replace("-", "")
    return time.strftime("%Y%m%d")


def yyyy_mm_dd(date_str: str | None = None) -> str:
    if date_str:
        return date_str
    return time.strftime("%Y-%m-%d")


def project_root() -> Path:
    return Path("/root/workspace/ai-agent-platform/agents/stock-tracker")


# ---- A-share symbol → realtime quote symbol ----
def symbol_to_realtime(symbol: str) -> str | None:
    """Convert `600519.SH` / `000001.SZ` / `600519` / `sh600519` → `sh600519` / `sz000001`."""
    if not symbol:
        return None
    s = str(symbol).strip()
    if not s:
        return None
    low = s.lower()
    if low.startswith("sh") or low.startswith("sz"):
        digits = "".join(ch for ch in low[2:] if ch.isdigit())
        if len(digits) == 6:
            return f"{low[:2]}{digits}"
        return None
    up = s.upper()
    if up.endswith(".SH"):
        digits = up[:-3]
        if digits.isdigit() and len(digits) == 6:
            return f"sh{digits}"
        return None
    if up.endswith(".SZ"):
        digits = up[:-3]
        if digits.isdigit() and len(digits) == 6:
            return f"sz{digits}"
        return None
    if up.endswith(".BJ"):
        return None
    if s.isdigit() and len(s) == 6:
        first = s[0]
        if first in ("0", "3"):
            return f"sz{s}"
        if first in ("6", "9"):
            return f"sh{s}"
        if first == "8":
            return None
    return None


def realtime_quotes(symbols: list[str]) -> dict[str, dict]:
    """Batch fetch realtime quotes; returns {bare_code: quote_dict}.

    bare_code is the 6-digit form (no exchange suffix).
    """
    rt_syms: list[str] = []
    rt_to_bare: dict[str, str] = {}
    for s in symbols:
        rt = symbol_to_realtime(s)
        if rt:
            rt_syms.append(rt)
            rt_to_bare[rt] = rt[2:]
    if not rt_syms:
        return {}
    try:
        payload = query_fin_data("/api/v1/realtime/quotes", {"symbols": ",".join(rt_syms)})
    except Exception as exc:  # noqa: BLE001
        return {"_error": {"error": str(exc)}}  # type: ignore
    out: dict[str, dict] = {}
    items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(items, list):
        return {}
    for it in items:
        if not isinstance(it, dict):
            continue
        rt_sym = it.get("symbol")
        bare = rt_to_bare.get(rt_sym, it.get("code"))
        if bare:
            out[bare] = it
    return out


# ---- Trade calendar ----
def is_trading_day(date_str_yyyymmdd: str) -> tuple[bool, dict]:
    try:
        payload = query_fin_data(
            "/api/v1/findata/stock/trade-cal",
            {"start_date": date_str_yyyymmdd, "end_date": date_str_yyyymmdd},
        )
    except Exception as exc:  # noqa: BLE001
        print(f"[trade-cal] ERROR: {exc} — assuming trading day", flush=True)
        return True, {"error": str(exc)}
    items = payload.get("items") or []
    if not items:
        print(f"[trade-cal] empty items for {date_str_yyyymmdd} — assuming trading day", flush=True)
        return True, payload
    return bool(items[0].get("is_open")), payload


def previous_trading_day(date_str_yyyymmdd: str) -> str | None:
    """Return the most recent trading-day yyyymmdd strictly before the given date."""
    try:
        # Look back up to 14 days to handle long holidays
        from datetime import datetime, timedelta
        d = datetime.strptime(date_str_yyyymmdd, "%Y%m%d")
        start = (d - timedelta(days=14)).strftime("%Y%m%d")
        end = (d - timedelta(days=1)).strftime("%Y%m%d")
        payload = query_fin_data(
            "/api/v1/findata/stock/trade-cal",
            {"start_date": start, "end_date": end},
        )
        items = payload.get("items") or []
        open_days = [it["cal_date"] for it in items if it.get("is_open")]
        if not open_days:
            return None
        return max(open_days)
    except Exception as exc:  # noqa: BLE001
        print(f"[previous_trading_day] {exc}", flush=True)
        return None


# ---- Quick smoke test ----
if __name__ == "__main__":
    print("[smoke] fin-data trade-cal today:")
    try:
        print(json.dumps(
            query_fin_data("/api/v1/findata/stock/trade-cal",
                           {"start_date": yyyymmdd(), "end_date": yyyymmdd()}),
            ensure_ascii=False, indent=2))
    except Exception as exc:
        print(f"  failed: {exc}")

    print("\n[smoke] realtime_quotes(['300678', '000049']):")
    print(json.dumps(realtime_quotes(["300678", "000049"]), ensure_ascii=False, indent=2))
