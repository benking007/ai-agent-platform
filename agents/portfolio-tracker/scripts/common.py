#!/usr/bin/env python3
"""Common utilities for portfolio-tracker scripts.

Three pillars:
  - query_fin_data(path, params): HTTP GET against local fin-data
  - call_llm(prompt): claude CLI first, fallback to codex exec
  - send_mail(to, subject, body_md): SMTP via ai-agent-platform/lib/email_sender.py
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
CLAUDE_TIMEOUT = int(os.environ.get("PT_CLAUDE_TIMEOUT", "300"))
CODEX_TIMEOUT = int(os.environ.get("PT_CODEX_TIMEOUT", "300"))
HTTP_TIMEOUT = int(os.environ.get("PT_HTTP_TIMEOUT", "30"))

# Make email_sender importable
_EMAIL_LIB_DIR = "/root/workspace/ai-agent-platform/lib"
if _EMAIL_LIB_DIR not in sys.path:
    sys.path.insert(0, _EMAIL_LIB_DIR)


# ---- fin-data HTTP helper ----
def query_fin_data(path: str, params: dict[str, Any] | None = None) -> dict:
    """GET against local fin-data. Returns parsed JSON.

    Args:
        path: endpoint path, e.g. "/api/v1/findata/stock/trade-cal"
        params: query string dict (None / empty allowed)

    Raises RuntimeError on transport / JSON failure.
    """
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
            cmd,
            input=prompt,
            capture_output=True,
            text=True,
            timeout=CLAUDE_TIMEOUT,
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
    # codex exec needs cwd outside git; /tmp is safe
    cmd = ["codex", "exec", "--skip-git-repo-check", "-"]
    t0 = time.time()
    try:
        result = subprocess.run(
            cmd,
            input=prompt,
            capture_output=True,
            text=True,
            timeout=CODEX_TIMEOUT,
            cwd="/tmp",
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
# Minimal CSS for HTML emails — embedded in <head>. Tables / code blocks /
# headers / quotes / flag-colors get readable styling without external assets.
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
    """Convert markdown → standalone HTML document (with <head><style>).
    Returns None if `markdown` package is unavailable (caller falls back to plain text).
    """
    try:
        import markdown as _md  # type: ignore
    except ImportError:
        return None
    try:
        html_body = _md.markdown(
            body_md,
            extensions=[
                "tables",          # GitHub-flavored tables
                "fenced_code",     # ``` code blocks
                "nl2br",           # treat newlines as <br>
                "sane_lists",      # better list parsing
            ],
            output_format="html5",
        )
    except Exception:  # noqa: BLE001
        return None
    # Escape subject for <title>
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
    to: str,
    subject: str,
    body_md: str,
    html_body: str,
    attachments: list[str] | None = None,
) -> dict:
    """Construct multipart/alternative (text + html) + optional file attachments,
    and send via Gmail SMTP using email_sender's config.

    Returns {ok: bool, to, subject, content_type: 'multipart/alternative', ...}.
    Raises only on import failure (caller wraps in try/except).
    """
    # Import SMTP config from the central email_sender module (single source of truth)
    from email_sender import (  # type: ignore
        SENDER_EMAIL,
        SENDER_NAME,
        SMTP_SERVER,
        SMTP_PORT,
        _get_password,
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

    # mixed (root) → alternative (text + html) + attachments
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

    # Attachments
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
        "ok": True,
        "to": to,
        "subject": subject,
        "content_type": "multipart/alternative",
        "html_size": len(html_body),
        "attachments_count": len(attachments or []),
        "simulated": False,
    }


def send_mail(
    to: str,
    subject: str,
    body_md: str,
    attachments: list[str] | None = None,
    md_attachment_name: str | None = None,
) -> dict:
    """Send mail with markdown body, rendered as both text/plain AND text/html.

    Behavior (2026-06-09 upgrade):
      - text/plain  = original markdown (老客户端兜底)
      - text/html   = markdown→HTML with embedded CSS (表格/代码块/标题渲染好)
      - Auto-attaches the markdown source as a .md file so the user can
        download the raw version. File name = md_attachment_name (default
        "report.md").
      - Falls back to plain-text-only if `markdown` package unavailable
        OR HTML rendering throws.
      - Falls back to email_sender.send_email_directly (legacy plain text)
        if HTML path imports/SMTP fail.

    Args (signature is backward-compatible — `md_attachment_name` is optional):
        to: recipient email address.
        subject: mail subject.
        body_md: body content as markdown.
        attachments: extra files to attach (paths).
        md_attachment_name: filename for the auto-generated .md attachment.
            Default "report.md". Pass empty string to skip auto-attach.

    Returns dict — always has `ok` key, plus diagnostic fields.
    """
    has_pwd = bool(os.environ.get("IMHUB_SMTP_PASS") or os.environ.get("EMAIL_PASSWORD"))
    if not has_pwd:
        print("[send_mail] SIMULATION MODE (no IMHUB_SMTP_PASS / EMAIL_PASSWORD)")
        print(f"[send_mail] To: {to}")
        print(f"[send_mail] Subject: {subject}")
        print(f"[send_mail] Body length: {len(body_md)} chars")
        print(f"[send_mail] Body head: {body_md[:400]}")
        return {"ok": False, "reason": "no_smtp_credentials", "simulated": True}

    # Decide attachment list (include auto md attachment unless explicitly suppressed)
    extra_attachments: list[str] = list(attachments or [])
    auto_md_path: str | None = None
    tmp_dir: str | None = None
    if md_attachment_name != "":  # "" → caller opted out
        try:
            import tempfile
            fname = (md_attachment_name or "report.md").strip() or "report.md"
            if not fname.lower().endswith(".md"):
                fname += ".md"
            tmp_dir = tempfile.mkdtemp(prefix="pt_mail_")
            auto_md_path = os.path.join(tmp_dir, fname)
            with open(auto_md_path, "w", encoding="utf-8") as f:
                f.write(body_md)
            extra_attachments.append(auto_md_path)
        except Exception as exc:  # noqa: BLE001
            print(f"[send_mail] auto md attach skipped: {exc}", flush=True)
            auto_md_path = None
            tmp_dir = None

    try:
        # Try HTML path first
        html_body = _render_markdown_html(body_md, subject)
        if html_body:
            try:
                result = _send_html_mail(to, subject, body_md, html_body, extra_attachments)
                return result
            except Exception as exc:  # noqa: BLE001
                print(f"[send_mail] html path failed → falling back to plain: {exc}", flush=True)

        # Fallback: legacy plain-text via email_sender.send_email_directly
        try:
            from email_sender import send_email_directly  # type: ignore
        except ImportError as exc:
            return {"ok": False, "reason": f"import_email_sender_failed: {exc}"}

        try:
            ok = send_email_directly(subject, body_md, to, attachments=extra_attachments)
            return {
                "ok": bool(ok),
                "to": to,
                "subject": subject,
                "content_type": "text/plain",
                "fallback": True,
                "simulated": False,
            }
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "reason": f"smtp_exception: {exc}", "simulated": False}
    finally:
        if tmp_dir:
            import shutil
            shutil.rmtree(tmp_dir, ignore_errors=True)


# ---- helpers ----
def yyyymmdd(date_str: str | None = None) -> str:
    """Returns YYYYMMDD for today (or for the passed YYYY-MM-DD)."""
    if date_str:
        return date_str.replace("-", "")
    return time.strftime("%Y%m%d")


def yyyy_mm_dd(date_str: str | None = None) -> str:
    if date_str:
        return date_str
    return time.strftime("%Y-%m-%d")


def project_root() -> Path:
    """Returns portfolio-tracker root directory."""
    return Path("/root/workspace/ai-agent-platform/agents/portfolio-tracker")


# ---- HK / Fund helpers (added 2026-06-09 to plug data gaps in closing/weekly briefs) ----
def _normalize_hk_code(ts_code: str) -> str:
    """Normalize HK code to 5-digit + .HK (e.g. 700 -> 00700.HK, 00700 -> 00700.HK)."""
    if not ts_code:
        return ts_code
    raw = ts_code.strip().upper()
    # strip .HK suffix if present
    bare = raw.split(".")[0]
    # left-pad with zeros to 5 digits
    bare = bare.zfill(5)
    return f"{bare}.HK"


def hk_realtime_quote(ts_code: str) -> dict:
    """Fetch HK stock realtime quote via Tencent (qt.gtimg.cn) through fin-data.

    Primary: /api/v1/realtime/quotes?symbols=hk{bare5}  (stable, no rate limit)
    Fallback 1: /api/v1/findata/hk/quote/realtime       (often 503 rate-limited)
    Fallback 2: dossier quote_5d (T-1 daily, marked stale)

    Returns dict (never raises):
      {
        ts_code: "00700.HK",
        last: 453.2,
        prev_close: 446.4,
        change: 6.8,
        change_percent: 1.52,
        open / high / low / volume: ...,
        price_timestamp: "2026-06-09T19:05:48+08:00",
        source: "realtime_quotes_tencent" | "tushare_hk_realtime" | "daily_t-1" | "unavailable",
        _stale: bool   # True only when falling back to daily
      }
    """
    raw = _normalize_hk_code(ts_code)
    bare5 = raw.split(".")[0]  # 5-digit
    rt_sym = f"hk{bare5}"

    # Primary: tencent realtime via fin-data
    try:
        payload = query_fin_data("/api/v1/realtime/quotes", {"symbols": rt_sym})
        items = payload.get("items") if isinstance(payload, dict) else None
        if isinstance(items, list) and items:
            it = items[0]
            if isinstance(it, dict) and isinstance(it.get("last"), (int, float)):
                return {
                    "ts_code": raw,
                    "name": it.get("name"),
                    "last": float(it.get("last")),
                    "prev_close": it.get("prev_close"),
                    "open": it.get("open"),
                    "high": it.get("high"),
                    "low": it.get("low"),
                    "change": it.get("change"),
                    "change_percent": it.get("change_percent"),
                    "volume": it.get("volume"),
                    "price_timestamp": (
                        payload.get("fetched_at") or it.get("time")
                    ),
                    "source": "realtime_quotes_tencent",
                    "_stale": False,
                }
    except Exception:  # noqa: BLE001
        pass

    # Fallback 1: tushare hk realtime (often 503)
    try:
        payload = query_fin_data("/api/v1/findata/hk/quote/realtime", {"ts_code": raw})
        if isinstance(payload, dict) and not payload.get("error"):
            close = (
                payload.get("close")
                or payload.get("last")
                or payload.get("price")
            )
            if not close and isinstance(payload.get("items"), list) and payload["items"]:
                it0 = payload["items"][0]
                if isinstance(it0, dict):
                    close = it0.get("close") or it0.get("last")
            if isinstance(close, (int, float)):
                return {
                    "ts_code": raw,
                    "last": float(close),
                    "price_timestamp": payload.get("trade_time")
                    or payload.get("trade_date"),
                    "source": "tushare_hk_realtime",
                    "_stale": False,
                }
    except Exception:  # noqa: BLE001
        pass

    # Fallback 2: dossier quote_5d daily (T-1)
    try:
        d = query_fin_data(
            "/api/v1/composite/hk-stock-dossier",
            {"code": bare5, "preset": "basic"},
        )
        q5d = d.get("quote_5d") if isinstance(d, dict) else None
        items = q5d.get("items") if isinstance(q5d, dict) else None
        if isinstance(items, list) and items:
            it0 = items[0]
            if isinstance(it0, dict) and isinstance(it0.get("close"), (int, float)):
                return {
                    "ts_code": raw,
                    "last": float(it0["close"]),
                    "change_percent": it0.get("pct_change"),
                    "price_timestamp": it0.get("trade_date"),
                    "source": "daily_t-1",
                    "_stale": True,
                }
    except Exception:  # noqa: BLE001
        pass

    return {
        "ts_code": raw,
        "error": "no_realtime_or_daily_available",
        "source": "unavailable",
        "_stale": True,
    }


def _hk_realtime_pct(ts_code: str) -> tuple[float | None, str | None]:
    """Return (change_percent, price_timestamp) for a HK ts_code, using
    hk_realtime_quote. Only returns non-stale (i.e. real intraday) data."""
    info = hk_realtime_quote(ts_code)
    if not isinstance(info, dict):
        return None, None
    if info.get("_stale"):
        return None, None
    pct = info.get("change_percent")
    if isinstance(pct, (int, float)):
        return float(pct), info.get("price_timestamp")
    return None, None


def hk_pe_ttm(ts_code: str, price: float | None = None) -> dict:
    """Compute Hong Kong stock PE-TTM from Tushare hk fina indicator + price.

    1. Normalize ts_code to 5-digit + .HK
    2. Pull eps_ttm from /api/v1/findata/hk/fina/indicator
    3. If price not provided, pull close from /api/v1/findata/hk/quote/realtime
    4. PE-TTM = price / eps_ttm

    Returns dict on success:
        {ts_code, eps_ttm, eps_end_date, price, price_source, pe_ttm, currency, _source}
    Returns dict on failure (does NOT raise):
        {ts_code, error, _source}
    """
    raw = _normalize_hk_code(ts_code)
    source = "tushare/hk/fina/indicator"
    try:
        ind = query_fin_data(
            "/api/v1/findata/hk/fina/indicator",
            {"ts_code": raw, "limit": 1},
        )
    except Exception as exc:  # noqa: BLE001
        return {"ts_code": raw, "error": f"fina_indicator_fetch_failed: {exc}", "_source": source}

    items = ind.get("items") if isinstance(ind, dict) else None
    if not items:
        return {"ts_code": raw, "error": "no_fundamentals", "_source": source}

    row = items[0] if isinstance(items[0], dict) else {}
    eps_ttm = row.get("eps_ttm")
    eps_end_date = row.get("end_date") or row.get("std_report_date")

    if not isinstance(eps_ttm, (int, float)) or not eps_ttm:
        return {
            "ts_code": raw,
            "error": "eps_ttm_missing_or_zero",
            "eps_end_date": eps_end_date,
            "_source": source,
        }

    used_price = price
    price_source = "caller_provided"
    if not isinstance(used_price, (int, float)) or not used_price:
        try:
            rt = query_fin_data("/api/v1/findata/hk/quote/realtime", {"ts_code": raw})
            if isinstance(rt, dict):
                if rt.get("error"):
                    return {
                        "ts_code": raw,
                        "error": f"price_fetch_failed: {rt.get('error')}",
                        "eps_ttm": eps_ttm,
                        "eps_end_date": eps_end_date,
                        "_source": source,
                    }
                # endpoint shape varies; try common fields
                close = (
                    rt.get("close")
                    or rt.get("last")
                    or rt.get("price")
                    or (rt.get("items", [{}])[0].get("close") if rt.get("items") else None)
                )
                if isinstance(close, (int, float)) and close:
                    used_price = float(close)
                    price_source = "tushare/hk/quote/realtime"
        except Exception as exc:  # noqa: BLE001
            return {
                "ts_code": raw,
                "error": f"price_fetch_exception: {exc}",
                "eps_ttm": eps_ttm,
                "eps_end_date": eps_end_date,
                "_source": source,
            }

    if not isinstance(used_price, (int, float)) or not used_price:
        return {
            "ts_code": raw,
            "error": "price_unavailable",
            "eps_ttm": eps_ttm,
            "eps_end_date": eps_end_date,
            "_source": source,
        }

    try:
        pe = float(used_price) / float(eps_ttm)
    except (TypeError, ValueError, ZeroDivisionError) as exc:
        return {
            "ts_code": raw,
            "error": f"pe_calc_failed: {exc}",
            "eps_ttm": eps_ttm,
            "price": used_price,
            "_source": source,
        }

    return {
        "ts_code": raw,
        "eps_ttm": float(eps_ttm),
        "eps_end_date": eps_end_date,
        "price": float(used_price),
        "price_source": price_source,
        "pe_ttm": round(pe, 4),
        "currency": "HKD",
        "_source": source,
    }


def hk_fundamental_fallback(ts_code: str, name: str | None = None) -> dict:
    """Fetch HK fundamental data via Tushare. For small-cap HK stocks with sparse
    coverage, returns an explicit sparse marker instead of failing silently.

    Returns full fundamentals dict on success, or
    {ts_code, name, error:"hk_fundamentals_sparse", _source:"fallback", _note: "..."}
    when Tushare has no data (does NOT raise).
    """
    raw = _normalize_hk_code(ts_code)
    source = "tushare/hk/fina/indicator"
    try:
        ind = query_fin_data(
            "/api/v1/findata/hk/fina/indicator",
            {"ts_code": raw, "limit": 1},
        )
    except Exception as exc:  # noqa: BLE001
        return {
            "ts_code": raw,
            "name": name,
            "error": f"fina_indicator_fetch_failed: {exc}",
            "_source": "fallback",
        }

    items = ind.get("items") if isinstance(ind, dict) else None
    if not items:
        return {
            "ts_code": raw,
            "name": name,
            "error": "hk_fundamentals_sparse",
            "_source": "fallback",
            "_note": "小盘港股财务覆盖稀疏；可手工去港交所披露易 (https://www.hkexnews.hk) 拉年报/中报",
        }

    row = items[0] if isinstance(items[0], dict) else {}
    return {
        "ts_code": raw,
        "name": name or row.get("name"),
        "end_date": row.get("end_date") or row.get("std_report_date"),
        "report_type": row.get("report_type"),
        "operate_income": row.get("operate_income"),
        "operate_income_yoy": row.get("operate_income_yoy"),
        "holder_profit": row.get("holder_profit"),
        "holder_profit_yoy": row.get("holder_profit_yoy"),
        "gross_profit_ratio": row.get("gross_profit_ratio"),
        "basic_eps": row.get("basic_eps"),
        "diluted_eps": row.get("diluted_eps"),
        "eps_ttm": row.get("eps_ttm"),
        "bps": row.get("bps"),
        "currency": "HKD",
        "_source": source,
    }


def a_realtime_quote(symbol: str) -> dict:
    """Fetch A-share realtime quote via Tencent (qt.gtimg.cn) through fin-data.

    Accepts both `000426.SZ`/`600519.SH` and `sz000426`/`sh600519` style codes.

    Returns dict (never raises):
      {
        ts_code: "000426.SZ",
        name: "兴业银锡",
        last: 36.13,
        prev_close: 35.06,
        change: 1.07,
        change_percent: 3.05,
        open / high / low / volume / amount: ...,
        price_timestamp: "2026-06-09T16:14:45+08:00",
        source: "realtime_quotes_tencent",
        _stale: False,
      }
    or
      {ts_code: "...", error: "...", source: "unavailable", _stale: True}
    """
    raw = (symbol or "").strip()
    if not raw:
        return {"ts_code": raw, "error": "empty_symbol", "source": "unavailable", "_stale": True}

    rt_sym = _symbol_to_realtime(raw)
    if not rt_sym:
        return {
            "ts_code": raw,
            "error": "symbol_unmappable",
            "source": "unavailable",
            "_stale": True,
        }

    # build canonical ts_code suffix form (e.g. 000426.SZ)
    bare = rt_sym[2:]
    prefix = rt_sym[:2].upper()  # SH or SZ
    ts_code = f"{bare}.{prefix}"

    try:
        payload = query_fin_data("/api/v1/realtime/quotes", {"symbols": rt_sym})
    except Exception as exc:  # noqa: BLE001
        return {
            "ts_code": ts_code,
            "error": f"fetch_failed: {exc}",
            "source": "unavailable",
            "_stale": True,
        }

    items = payload.get("items") if isinstance(payload, dict) else None
    if not isinstance(items, list) or not items:
        return {
            "ts_code": ts_code,
            "error": "no_items",
            "source": "unavailable",
            "_stale": True,
        }

    it = items[0]
    if not isinstance(it, dict) or not isinstance(it.get("last"), (int, float)):
        return {
            "ts_code": ts_code,
            "error": "no_last_price",
            "source": "unavailable",
            "_stale": True,
        }

    return {
        "ts_code": ts_code,
        "name": it.get("name"),
        "last": float(it.get("last")),
        "prev_close": it.get("prev_close"),
        "open": it.get("open"),
        "high": it.get("high"),
        "low": it.get("low"),
        "change": it.get("change"),
        "change_percent": it.get("change_percent"),
        "volume": it.get("volume"),
        "amount": it.get("amount"),
        "price_timestamp": (
            it.get("time") or (payload.get("fetched_at") if isinstance(payload, dict) else None)
        ),
        "source": "realtime_quotes_tencent",
        "_stale": False,
    }


def _symbol_to_realtime(symbol: str) -> str | None:
    """Convert an A-share symbol (`600519.SH`, `000001.SZ`, `600519`, `sh600519`)
    to the format used by `/api/v1/realtime/quotes` (lower-cased `sh` / `sz` prefix).

    Returns None for codes we cannot map (e.g. Beijing Stock Exchange 8xxxxx).
    """
    if not symbol:
        return None
    s = str(symbol).strip()
    if not s:
        return None
    low = s.lower()
    # already prefixed (sh600519 / sz000001)
    if low.startswith("sh") or low.startswith("sz"):
        digits = "".join(ch for ch in low[2:] if ch.isdigit())
        if len(digits) == 6:
            return f"{low[:2]}{digits}"
        return None
    # suffix form: 600519.SH / 000001.SZ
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
        return None  # Beijing exchange not supported by tencent realtime
    # bare 6-digit code → guess by first digit
    if s.isdigit() and len(s) == 6:
        first = s[0]
        if first in ("0", "3"):
            return f"sz{s}"
        if first in ("6", "9"):
            return f"sh{s}"
        if first == "8":  # BSE
            return None
    return None


_HOLDINGS_CACHE: dict | None = None


def _load_holdings_yaml() -> dict:
    """Lazy-load holdings.yaml into a flat dict keyed by `code` (e.g. '014156.OF').

    Returns empty dict on any error (no raise). Cached in module-level var.
    """
    global _HOLDINGS_CACHE
    if _HOLDINGS_CACHE is not None:
        return _HOLDINGS_CACHE
    out: dict = {}
    try:
        import yaml  # type: ignore
    except ImportError:
        _HOLDINGS_CACHE = out
        return out
    path = project_root() / "holdings.yaml"
    if not path.exists():
        _HOLDINGS_CACHE = out
        return out
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except Exception:  # noqa: BLE001
        _HOLDINGS_CACHE = out
        return out
    for bucket in raw.values():
        if not isinstance(bucket, list):
            continue
        for entry in bucket:
            if not isinstance(entry, dict):
                continue
            key = entry.get("code") or entry.get("ts_code")
            if key:
                out[key] = entry
    _HOLDINGS_CACHE = out
    return out


def _sw_index_pct_today(ts_code: str, today_yyyymmdd: str) -> tuple[float | None, str | None]:
    """Fetch latest available SW industry index pct_change. Looks back 5
    calendar days from today to tolerate ingestion lag.

    Returns (pct_change, used_trade_date) or (None, None).
    """
    try:
        yr, mo, dy = int(today_yyyymmdd[:4]), int(today_yyyymmdd[4:6]), int(today_yyyymmdd[6:8])
        start_dt = time.strftime(
            "%Y%m%d",
            time.gmtime(time.mktime((yr, mo, dy, 0, 0, 0, 0, 0, 0)) - 7 * 86400),
        )
    except Exception:  # noqa: BLE001
        start_dt = today_yyyymmdd
    try:
        payload = query_fin_data(
            "/api/v1/findata/index/sector/sw",
            {"ts_code": ts_code, "start_date": start_dt, "end_date": today_yyyymmdd},
        )
    except Exception:  # noqa: BLE001
        return None, None
    items = payload.get("items") if isinstance(payload, dict) else None
    if not items or not isinstance(items, list):
        return None, None
    # items are sorted by trade_date desc per fin-data convention
    for it in items:
        if not isinstance(it, dict):
            continue
        pct = it.get("pct_change")
        td = it.get("trade_date")
        if isinstance(pct, (int, float)):
            return float(pct), td
    return None, None


def _global_index_pct_today(ts_code: str) -> tuple[float | None, str | None]:
    """Fetch latest available global index pct_chg (e.g. IXIC = NASDAQ Composite).

    NOTE (2026-06-09 fix): For QDII funds, the "今日公布的 NAV" actually reflects
    the *previous US trading session* (which closes ~04:00 Beijing time of the
    publish day). So the "最新一根可用 K" IS what we want — we explicitly do
    NOT require trade_date == today. Caller records returned trade_date as
    `_proxy_date` for debugging.

    Caveat: tushare IXIC mirror in fin-data has typical T+1~T+2 ingestion lag,
    so the latest K may not yet be the most recent US session. For accurate
    "previous US session" use `_etf_us_daily_pct_today('QQQ')` instead, which
    ingests faster.
    """
    try:
        payload = query_fin_data(
            "/api/v1/findata/index/quote/global", {"ts_code": ts_code, "limit": 1}
        )
    except Exception:  # noqa: BLE001
        return None, None
    items = payload.get("items") if isinstance(payload, dict) else None
    if not items or not isinstance(items, list):
        return None, None
    for it in items:
        if not isinstance(it, dict):
            continue
        pct = it.get("pct_chg") or it.get("pct_change")
        td = it.get("trade_date")
        if isinstance(pct, (int, float)):
            return float(pct), td
    return None, None


def _etf_us_daily_pct_today(ts_code: str) -> tuple[float | None, str | None]:
    """Fetch latest available US ETF / stock daily pct_change via fin-data
    `/api/v1/findata/us/quote/daily`. Examples: QQQ, SPY, IWM, AAPL.

    Same semantic as `_global_index_pct_today` — for QDII proxy use,
    "most-recent K" = previous US trading session = exactly what CN-listed
    QDII 今日公布的净值 is computed on.

    Empirically (2026-06-09) the us_daily mirror ingests ~6h ahead of the
    IXIC global mirror, so this is the more reliable primary proxy.
    """
    if not ts_code:
        return None, None
    code = str(ts_code).strip()
    # strip common suffixes — fin-data us_daily expects bare symbol
    for suf in (".O", ".N", ".US"):
        if code.upper().endswith(suf):
            code = code[: -len(suf)]
            break
    try:
        payload = query_fin_data(
            "/api/v1/findata/us/quote/daily", {"ts_code": code, "limit": 1}
        )
    except Exception:  # noqa: BLE001
        return None, None
    items = payload.get("items") if isinstance(payload, dict) else None
    if not items or not isinstance(items, list):
        return None, None
    for it in items:
        if not isinstance(it, dict):
            continue
        pct = it.get("pct_change") or it.get("pct_chg")
        td = it.get("trade_date")
        if isinstance(pct, (int, float)):
            return float(pct), td
    return None, None


def _commodity_pct_today(product_key: str) -> tuple[float | None, str | None]:
    """Fetch realtime precious-metals change_percent for a product_key
    (e.g. hf_XAU = 伦敦金, hf_XAG = 伦敦银)."""
    try:
        payload = query_fin_data("/api/v1/realtime/precious-metals", None)
    except Exception:  # noqa: BLE001
        return None, None
    items = payload.get("items") if isinstance(payload, dict) else None
    if not items or not isinstance(items, list):
        return None, None
    for it in items:
        if not isinstance(it, dict):
            continue
        if it.get("product_key") != product_key:
            continue
        pct = it.get("change_percent")
        td = it.get("date") or it.get("update_time")
        if isinstance(pct, (int, float)):
            return float(pct), td
    return None, None


def _realtime_quote_pct(symbol: str) -> tuple[float | None, str | None]:
    """Fetch single-symbol realtime change_percent (qt.gtimg.cn via fin-data).

    Accepts:
      - prefixed lower-case (sh000905 / sz159632)
      - suffix form (510500.SH / 159632.SZ)
      - bare 6-digit (we'll guess via _symbol_to_realtime)

    Returns (change_percent, time_str) or (None, None).
    """
    if not symbol:
        return None, None
    raw = str(symbol).strip()
    # already in qt format?
    low = raw.lower()
    if low.startswith(("sh", "sz")) and len(low) >= 8:
        sym = low
    else:
        sym = _symbol_to_realtime(raw)
    if not sym:
        return None, None
    try:
        payload = query_fin_data("/api/v1/realtime/quotes", {"symbols": sym})
    except Exception:  # noqa: BLE001
        return None, None
    items = payload.get("items") if isinstance(payload, dict) else None
    if not items or not isinstance(items, list):
        return None, None
    for it in items:
        if not isinstance(it, dict):
            continue
        if (it.get("symbol") or "").lower() != sym.lower():
            continue
        pct = it.get("change_percent") or it.get("pct_change") or it.get("pct_chg")
        td = it.get("time") or it.get("trade_date")
        if isinstance(pct, (int, float)):
            return float(pct), td
    return None, None


def _sw_industries_weighted_pct(
    industries: dict, today_yyyymmdd: str
) -> tuple[float | None, list[dict]]:
    """Weighted SW industry daily pct_change (兜底用 sw_daily 接口，可能 T+1)."""
    if not isinstance(industries, dict) or not industries:
        return None, []
    raw_weights = {k: float(v) for k, v in industries.items() if isinstance(v, (int, float))}
    if not raw_weights:
        return None, []
    fetched: list[dict] = []
    for code, weight in raw_weights.items():
        pct, td = _sw_index_pct_today(code, today_yyyymmdd)
        fetched.append({
            "code": code,
            "weight_pct": weight,
            "pct_change": pct,
            "trade_date": td,
            "ok": pct is not None,
        })
    usable = [f for f in fetched if f["ok"]]
    if not usable:
        return None, fetched
    total_w = sum(f["weight_pct"] for f in usable)
    if total_w <= 0:
        return None, fetched
    weighted = 0.0
    for f in usable:
        nw = f["weight_pct"] / total_w
        f["normalized_weight"] = round(nw, 4)
        f["contribution_pct"] = round(nw * f["pct_change"], 4)
        weighted += f["contribution_pct"]
    return round(weighted, 4), fetched


def _try_proxy_entry(
    entry: dict, today_yyyymmdd: str
) -> tuple[float | None, str | None, dict]:
    """Try a single proxy-chain entry. Returns (pct, identifier, debug_info).

    The identifier is a stable string like "benchmark_index_realtime:sh000905"
    used as `sector_source_used`. debug_info has shape:
      {type, symbol/code/product_key, success, pct, error}
    """
    if not isinstance(entry, dict):
        return None, None, {"type": "invalid", "success": False, "error": "not_a_dict"}
    if entry.get("disabled"):
        return None, None, {"type": entry.get("type"), "success": False, "error": "disabled"}

    etype = entry.get("type")
    debug = {"type": etype, "success": False}

    try:
        if etype == "benchmark_index_realtime":
            sym = entry.get("symbol")
            debug["symbol"] = sym
            pct, td = _realtime_quote_pct(sym)
            if pct is None:
                debug["error"] = "no_realtime_quote"
                return None, None, debug
            debug["success"] = True
            debug["pct"] = pct
            debug["time"] = td
            return pct, f"benchmark_index_realtime:{sym}", debug

        if etype == "etf_realtime":
            code = entry.get("code")
            debug["code"] = code
            pct, td = _realtime_quote_pct(code)
            if pct is None:
                debug["error"] = "no_realtime_quote"
                return None, None, debug
            debug["success"] = True
            debug["pct"] = pct
            debug["time"] = td
            return pct, f"etf_realtime:{code}", debug

        if etype == "commodity_realtime":
            pk = entry.get("product_key")
            debug["product_key"] = pk
            pct, td = _commodity_pct_today(pk)
            if pct is None:
                debug["error"] = "no_commodity_pct"
                return None, None, debug
            debug["success"] = True
            debug["pct"] = pct
            debug["time"] = td
            return pct, f"commodity_realtime:{pk}", debug

        if etype == "sw_daily_lagged":
            industries = entry.get("industries")
            debug["industries"] = industries
            pct, details = _sw_industries_weighted_pct(industries or {}, today_yyyymmdd)
            debug["details"] = details
            if pct is None:
                debug["error"] = "all_sw_industries_failed"
                return None, None, debug
            debug["success"] = True
            debug["pct"] = pct
            # use first industry code as fingerprint
            first_code = next(iter((industries or {}).keys()), "?")
            return pct, f"sw_daily_lagged:{first_code}+{len(industries or {})-1}more", debug

        if etype == "global_index_daily":
            sym = entry.get("symbol")
            debug["symbol"] = sym
            pct, td = _global_index_pct_today(sym)
            if pct is None:
                debug["error"] = "no_global_index_pct"
                return None, None, debug
            debug["success"] = True
            debug["pct"] = pct
            debug["trade_date"] = td
            debug["_proxy_date"] = td  # for closing_brief debug
            return pct, f"global_index_daily:{sym}", debug

        if etype == "etf_us_daily":
            sym = entry.get("symbol") or entry.get("code")
            debug["symbol"] = sym
            pct, td = _etf_us_daily_pct_today(sym)
            if pct is None:
                debug["error"] = "no_us_daily_pct"
                return None, None, debug
            debug["success"] = True
            debug["pct"] = pct
            debug["trade_date"] = td
            debug["_proxy_date"] = td  # for closing_brief debug
            return pct, f"etf_us_daily:{sym}", debug

        if etype == "mx_industry_realtime":
            # 配额敏感，默认通过 disabled=true 跳过；若未来开启再调 mx_data
            debug["error"] = "not_implemented_skipped"
            return None, None, debug

        if etype == "global_index_realtime":
            # 留位
            debug["error"] = "not_implemented_skipped"
            return None, None, debug

        debug["error"] = f"unknown_type:{etype}"
        return None, None, debug
    except Exception as exc:  # noqa: BLE001
        debug["error"] = f"exception:{exc}"
        return None, None, debug


def _compute_sector_proxy_chain(
    entry: dict, today_yyyymmdd: str
) -> tuple[float | None, str | None, list[dict]]:
    """Walk proxy_chain in order; return first success.

    Returns: (pct, source_used, attempts) where attempts is a list of debug dicts.
    """
    if not isinstance(entry, dict):
        return None, None, []
    chain = entry.get("proxy_chain")
    if not isinstance(chain, list) or not chain:
        return None, None, []
    attempts: list[dict] = []
    for item in chain:
        pct, source_id, debug = _try_proxy_entry(item, today_yyyymmdd)
        attempts.append(debug)
        if pct is not None:
            return pct, source_id, attempts
    return None, None, attempts


def _compute_sector_proxy(
    entry: dict, today_yyyymmdd: str
) -> tuple[float | None, list[dict], str]:
    """Compute the sector-proxy weighted pct% **per 100% of residual NAV**.

    Reads `industry_distribution` / `global_index_proxy` / `commodity_proxy`
    from a holdings.yaml entry. Returns (weighted_pct, details, mode).

    NOTE: This is the LEGACY path (pre-2026-06-09). New code should use
    `_compute_sector_proxy_chain(entry, ...)` first, falling back to this only
    if `proxy_chain` is missing or fully fails. See estimate_fund_nav_today
    for the orchestrator.

    The weighted_pct returned is the *pure proxy* level (e.g. if SW-电子
    fell -4.33% and SW-机械设备 rose +1%, the residual covered by industry
    proxy returns -3% etc.) — caller applies the residual-ratio multiplier
    (1 - top10_total_ratio).

    Weights in YAML are interpreted relative to the residual (not absolute
    NAV%). They are renormalized to sum to 100 to be defensive.
    """
    if not isinstance(entry, dict):
        return None, [], "no_config"

    details: list[dict] = []
    industry = entry.get("industry_distribution")
    global_idx = entry.get("global_index_proxy")
    commodity = entry.get("commodity_proxy")

    if industry and isinstance(industry, dict):
        mode = "sw_industry"
        bag = industry
        fetcher = lambda c: _sw_index_pct_today(c, today_yyyymmdd)
    elif global_idx and isinstance(global_idx, dict):
        mode = "global_index"
        bag = global_idx
        fetcher = lambda c: _global_index_pct_today(c)
    elif commodity and isinstance(commodity, dict):
        mode = "commodity"
        bag = commodity
        fetcher = lambda c: _commodity_pct_today(c)
    else:
        return None, [], "no_config"

    raw_weights = {k: float(v) for k, v in bag.items() if isinstance(v, (int, float))}
    if not raw_weights:
        return None, [], mode + "_empty"

    fetched: list[dict] = []
    for code, weight in raw_weights.items():
        pct, td = fetcher(code)
        fetched.append({
            "code": code,
            "weight_pct": weight,
            "pct_change": pct,
            "trade_date": td,
            "ok": pct is not None,
        })

    usable = [f for f in fetched if f["ok"]]
    if not usable:
        return None, fetched, mode + "_all_failed"

    usable_weight_sum = sum(f["weight_pct"] for f in usable)
    if usable_weight_sum <= 0:
        return None, fetched, mode + "_zero_weight"

    weighted_pct = 0.0
    for f in usable:
        norm_w = f["weight_pct"] / usable_weight_sum
        contrib = norm_w * f["pct_change"]
        f["normalized_weight"] = round(norm_w, 4)
        f["contribution_pct"] = round(contrib, 4)
        weighted_pct += contrib

    details = fetched
    return round(weighted_pct, 4), details, mode


# ---- QDII top10 fetcher (mx_data fallback, added 2026-06-09) ----
_MX_API_URL = "https://mkapi2.dfcfs.com/finskillshub/api/claw/query"
_QDII_TOP10_CACHE: dict = {}  # code → (timestamp, result)
_QDII_TOP10_TTL_SEC = 12 * 3600  # 12h — top10 only updates quarterly


def _fetch_qdii_top10_mx(code: str) -> dict:
    """Fetch QDII fund top10 holdings via mx_data (东方财富妙想).

    Tushare's `fund/portfolio` endpoint has no coverage for many QDII funds
    (016665, 021277 etc.). mx_data fills the gap.

    Args:
        code: fund code, with or without .OF (e.g. '016665' or '016665.OF')

    Returns dict on success:
        {
          "code": "016665.OF",
          "report_period": "2025-12-31",
          "items": [
            {"symbol": "AVGO.O", "name": "博通", "stk_mkv_ratio": 5.8, "market": "us"},
            {"symbol": "300308.SZ", "name": "中际旭创", "stk_mkv_ratio": 3.88, "market": "a"},
            ...
          ],
          "_source": "mx_data:basic.10jqka.com.cn",
          "_cached": false,
        }
    Returns dict on failure (does NOT raise):
        {"code": ..., "error": "...", "_source": "..."}
    """
    bare = (code or "").split(".")[0]
    if not bare:
        return {"code": code, "error": "empty_code", "_source": "mx_data"}
    cache_key = bare

    # cache hit
    if cache_key in _QDII_TOP10_CACHE:
        ts, cached = _QDII_TOP10_CACHE[cache_key]
        if time.time() - ts < _QDII_TOP10_TTL_SEC:
            out = dict(cached)
            out["_cached"] = True
            return out

    api_key = os.environ.get("MX_APIKEY")
    if not api_key:
        return {"code": code, "error": "no_mx_apikey", "_source": "mx_data"}

    try:
        import requests  # type: ignore
    except ImportError:
        return {"code": code, "error": "requests_not_installed", "_source": "mx_data"}

    query = f"{bare}.OF 基金前十大重仓股"
    headers = {"Content-Type": "application/json", "apikey": api_key}
    payload_req = {"toolQuery": query}
    source = "mx_data:basic.10jqka.com.cn"
    try:
        resp = requests.post(_MX_API_URL, json=payload_req, headers=headers, timeout=20)
    except Exception as exc:  # noqa: BLE001
        return {"code": code, "error": f"mx_http_failed: {exc}", "_source": source}

    if resp.status_code != 200:
        return {
            "code": code,
            "error": f"mx_http_{resp.status_code}",
            "_source": source,
        }

    try:
        body = resp.json()
    except Exception as exc:  # noqa: BLE001
        return {"code": code, "error": f"mx_json_parse: {exc}", "_source": source}

    # Unwrap nested envelope: body.data.data.searchDataResultDTO.dataTableDTOList
    tables = None
    if isinstance(body, dict):
        outer = body.get("data")
        if isinstance(outer, dict):
            inner = outer.get("data")
            if isinstance(inner, dict):
                search_result = inner.get("searchDataResultDTO")
                if isinstance(search_result, dict):
                    tables = search_result.get("dataTableDTOList")
                if tables is None:
                    tables = inner.get("dataTableDTOList")
    if not isinstance(tables, list) or not tables:
        return {"code": code, "error": "mx_no_tables", "_source": source}

    t0 = tables[0]  # first table = latest period
    if not isinstance(t0, dict):
        return {"code": code, "error": "mx_table0_not_dict", "_source": source}

    tbl = t0.get("table") or {}
    codes = tbl.get("STOCK_CODE") or []
    names = tbl.get("headName") or []
    ratios = tbl.get("NETASSET_RATIO") or []
    if not codes:
        return {"code": code, "error": "mx_no_stock_codes", "_source": source}

    field = t0.get("field") or {}
    end_date = field.get("endDate") or ""
    report_period = end_date.split(" ")[0] if end_date else None

    items: list[dict] = []
    for i, sym in enumerate(codes):
        if not sym:
            continue
        sym = str(sym).strip()
        nm = names[i] if i < len(names) else None
        rraw = ratios[i] if i < len(ratios) else None
        try:
            ratio = float(rraw) if rraw not in (None, "", "-") else None
        except (TypeError, ValueError):
            ratio = None
        # classify market by suffix
        up = sym.upper()
        if up.endswith(".O") or up.endswith(".N"):
            market = "us"
        elif up.endswith(".SH") or up.endswith(".SZ"):
            market = "a"
        elif up.endswith(".HK") or (sym.isdigit() and len(sym) in (4, 5)):
            market = "hk"
        elif up.startswith("JP") or (len(up) >= 12 and up[:2].isalpha()):
            # JP/UK/NL/DE/FR ISINs and pseudo-codes (AIR FP, 0A8Z.LD)
            market = "intl"
        else:
            market = "unknown"
        items.append({
            "symbol": sym,
            "name": nm,
            "stk_mkv_ratio": ratio,
            "market": market,
        })

    result = {
        "code": f"{bare}.OF",
        "report_period": report_period,
        "items": items,
        "_source": source,
        "_cached": False,
    }
    _QDII_TOP10_CACHE[cache_key] = (time.time(), result)
    return result


def _top10_contribution(holding: dict, today_yyyymmdd: str) -> tuple[float | None, dict]:
    """Compute a single top10 holding's contribution to fund-level pct.

    Routes by `market` field:
      - "us"  → us/quote/daily (NVDA, AAPL etc., uses last available US session)
      - "a"   → realtime/quotes (300308.SZ etc., uses today's CN session)
      - "hk"  → SKIPPED (would need realtime HK; deferred)
      - "intl"→ SKIPPED (Japan / EU listings have no daily endpoint in fin-data)

    Returns (contribution_pct, debug_dict). debug always populated.
    Contribution = ratio% / 100 * pct% (final unit: percentage points
    of fund-level NAV).
    """
    sym = holding.get("symbol") or ""
    name = holding.get("name")
    ratio = holding.get("stk_mkv_ratio")
    market = holding.get("market") or "unknown"
    debug: dict = {
        "symbol": sym,
        "name": name,
        "stk_mkv_ratio": ratio,
        "market": market,
        "resolved": False,
    }
    if not isinstance(ratio, (int, float)):
        debug["note"] = "no_ratio"
        return None, debug

    pct = None
    td = None
    if market == "us":
        # strip .O/.N → bare ticker
        bare = sym
        for suf in (".O", ".N", ".US"):
            if bare.upper().endswith(suf):
                bare = bare[: -len(suf)]
                break
        pct, td = _etf_us_daily_pct_today(bare)
        debug["us_symbol"] = bare
    elif market == "a":
        pct, td = _realtime_quote_pct(sym)
    elif market == "hk":
        pct, td = _hk_realtime_pct(sym)
        if pct is None:
            debug["note"] = "hk_realtime_unavailable"
            return None, debug
    elif market == "intl":
        debug["note"] = "intl_listing_no_daily_in_fin_data"
        return None, debug
    else:
        debug["note"] = f"unknown_market:{market}"
        return None, debug

    if not isinstance(pct, (int, float)):
        debug["note"] = "pct_fetch_failed"
        return None, debug

    contrib = float(ratio) / 100.0 * float(pct)
    debug.update({
        "resolved": True,
        "pct_change": float(pct),
        "trade_date": td,
        "contribution_pct": round(contrib, 4),
    })
    return contrib, debug


def estimate_fund_nav_today(code: str) -> dict:
    """Estimate today's fund NAV via top10-holdings-weighted intraday move,
    PLUS a sector-proxy estimate for the residual (non-top10) portion.

    Two-layer algorithm (added 2026-06-09):
      top10_part      = SUM(top10_ratio% * realtime_stock_pct%)   [high precision]
      sector_proxy    = SUM(industry_weight% * sector_index_pct%) [medium precision]
      residual_ratio  = (1 - top10_total_ratio / 100)
      combined_pct    = top10_part + residual_ratio * sector_proxy
      estimated_nav   = latest_nav * (1 + combined_pct / 100)

    Sector-proxy source is decided by holdings.yaml entry:
      - `industry_distribution: {801080.SI: 30.18, ...}` → SW L1 industry
        index pct_change (A-share funds — coverage typically 90%+ if configured)
      - `global_index_proxy:    {IXIC: 100.0, ...}`     → global index pct_chg
        (QDII funds; uses last available US session — note that US session
        runs *during* Asia close so this is the prior-night move)
      - `commodity_proxy:       {hf_XAU: 100.0, ...}`   → precious-metals
        realtime change_percent (e.g. 001302 gold)

    Fallback chain:
      - YAML missing → top10_only
      - All proxy fetches fail → top10_only with warning
      - top10 missing → sector_proxy_only (covers QDII case where Tushare
        fund-portfolio has no detail)
      - Both missing → returns error dict (does NOT raise)

    MEMORY.md (2026-06-04): "基金净值预估必须走 top10 加权" — note that the
    sector_proxy here is only applied to the residual (non-top10) portion,
    so this is **strictly additive** to top10 weighting and does not regress
    the precision of the top10 component. The single-factor model that
    caused the 3.5pct error on 002207 (forecasting *whole NAV* from gold)
    is explicitly NOT what this does.
    """
    bare = (code or "").split(".")[0]
    source = "composite/fund-dossier + realtime/quotes + sector_proxy"
    try:
        d = query_fin_data(
            "/api/v1/composite/fund-dossier", {"code": bare, "preset": "basic"}
        )
    except Exception as exc:  # noqa: BLE001
        return {"code": code, "error": f"fund_dossier_fetch_failed: {exc}", "_source": source}

    nav5 = d.get("nav_5d") if isinstance(d, dict) else None
    portfolio = d.get("portfolio") if isinstance(d, dict) else None
    if not isinstance(nav5, dict):
        return {"code": code, "error": "nav_5d_missing", "_source": source}
    latest_nav = nav5.get("latest_nav")
    latest_date = nav5.get("latest_date")
    if not isinstance(latest_nav, (int, float)) or not latest_nav:
        return {
            "code": code,
            "error": "latest_nav_missing",
            "latest_date": latest_date,
            "_source": source,
        }

    top10 = []
    report_period = None
    top10_source = "tushare/fund/portfolio"  # default
    if isinstance(portfolio, dict):
        top10 = portfolio.get("items") or []
        report_period = portfolio.get("report_period")

    # ---- Step 1: top10 part (existing logic, now non-fatal when missing) ----
    today_yyyymmdd_local = yyyymmdd()
    holdings_cfg = _load_holdings_yaml().get(code, {})

    # QDII fallback chain: mx_data → holdings.yaml top10_static → none.
    is_qdii = bool(holdings_cfg.get("qdii")) or holdings_cfg.get("top10_source") == "mx_data"
    if not top10 and is_qdii:
        # Attempt 1: mx_data (consumes MX_APIKEY quota)
        mx_top = _fetch_qdii_top10_mx(code)
        mx_items = mx_top.get("items") if isinstance(mx_top, dict) else None
        if isinstance(mx_items, list) and mx_items:
            top10 = mx_items
            report_period = mx_top.get("report_period") or report_period
            top10_source = mx_top.get("_source", "mx_data")
        else:
            # Attempt 2: holdings.yaml top10_static (manually maintained per quarter)
            static_cfg = holdings_cfg.get("top10_static")
            if isinstance(static_cfg, dict):
                static_items = static_cfg.get("items") or []
                if isinstance(static_items, list) and static_items:
                    top10 = static_items
                    report_period = (
                        static_cfg.get("report_period") or report_period
                    )
                    mx_err = mx_top.get("error") if isinstance(mx_top, dict) else "unknown"
                    top10_source = f"holdings.yaml:top10_static (mx_fallback_reason={mx_err})"

    top10_weighted_pct = 0.0
    top10_total_ratio = 0.0
    top10_details: list[dict] = []
    top10_unresolved: list[dict] = []
    top10_error: str | None = None

    if not top10:
        top10_error = "no_top10_holdings"
    else:
        # Two paths: legacy A-share (no `market` field, batch realtime) vs.
        # QDII mixed (has `market` field per holding, route per holding).
        is_mixed = any(isinstance(h, dict) and h.get("market") for h in top10)

        if is_mixed:
            # QDII path: route each holding to us/quote/daily or realtime/quotes
            for h in top10:
                if not isinstance(h, dict):
                    continue
                contrib, debug = _top10_contribution(h, today_yyyymmdd_local)
                if contrib is not None and isinstance(h.get("stk_mkv_ratio"), (int, float)):
                    top10_weighted_pct += contrib
                    top10_total_ratio += float(h["stk_mkv_ratio"])
                    top10_details.append(debug)
                else:
                    top10_unresolved.append(debug)
        else:
            # Legacy A-share path: batch /api/v1/realtime/quotes
            resolved: list[dict] = []
            for h in top10:
                if not isinstance(h, dict):
                    continue
                sym = h.get("symbol") or h.get("ts_code")
                ratio = h.get("stk_mkv_ratio")
                rt_sym = _symbol_to_realtime(sym) if sym else None
                if not rt_sym:
                    top10_unresolved.append({
                        "symbol": sym,
                        "stk_mkv_ratio": ratio,
                        "reason": "symbol_unmappable",
                    })
                    continue
                resolved.append({"symbol": sym, "rt_symbol": rt_sym, "stk_mkv_ratio": ratio})

            if not resolved:
                top10_error = "no_resolvable_top10_symbols"
            else:
                syms_param = ",".join(r["rt_symbol"] for r in resolved)
                try:
                    rt = query_fin_data("/api/v1/realtime/quotes", {"symbols": syms_param})
                except Exception as exc:  # noqa: BLE001
                    rt = None
                    top10_error = f"realtime_quotes_fetch_failed: {exc}"

                if rt is not None:
                    rt_items = rt.get("items") if isinstance(rt, dict) else None
                    if not isinstance(rt_items, list):
                        top10_error = "realtime_quotes_no_items"
                    else:
                        rt_by_symbol = {
                            (it.get("symbol") or "").lower(): it
                            for it in rt_items
                            if isinstance(it, dict)
                        }
                        for r in resolved:
                            rt_sym = r["rt_symbol"]
                            ratio = r.get("stk_mkv_ratio")
                            item = rt_by_symbol.get(rt_sym.lower())
                            pct = item.get("change_percent") if isinstance(item, dict) else None
                            if isinstance(ratio, (int, float)) and isinstance(pct, (int, float)):
                                contrib = float(ratio) / 100.0 * float(pct)
                                top10_weighted_pct += contrib
                                top10_total_ratio += float(ratio)
                                top10_details.append({
                                    "symbol": r["symbol"],
                                    "rt_symbol": rt_sym,
                                    "stk_mkv_ratio": ratio,
                                    "change_percent": pct,
                                    "contribution_pct": round(contrib, 4),
                                })
                            else:
                                top10_details.append({
                                    "symbol": r["symbol"],
                                    "rt_symbol": rt_sym,
                                    "stk_mkv_ratio": ratio,
                                    "change_percent": pct,
                                    "contribution_pct": None,
                                    "note": "missing ratio or pct",
                                })

    top10_part_ok = top10_total_ratio > 0

    # ---- Step 2: sector proxy part ----
    # New (2026-06-09): walk proxy_chain first; legacy fields are fallback.
    sector_source_used: str | None = None
    sector_chain_attempts: list[dict] = []
    chain_pct, chain_source, chain_attempts = _compute_sector_proxy_chain(
        holdings_cfg, today_yyyymmdd_local
    )
    sector_chain_attempts = chain_attempts

    if isinstance(chain_pct, (int, float)):
        sector_weighted_pct = round(float(chain_pct), 4)
        sector_details = chain_attempts  # for transparency; legacy callers tolerate this
        sector_mode = "proxy_chain"
        sector_source_used = chain_source
    else:
        # fall back to legacy industry_distribution / global_index_proxy / commodity_proxy
        sector_weighted_pct, sector_details, sector_mode = _compute_sector_proxy(
            holdings_cfg, today_yyyymmdd_local
        )
        if isinstance(sector_weighted_pct, (int, float)):
            sector_source_used = f"legacy:{sector_mode}"

    sector_part_ok = isinstance(sector_weighted_pct, (int, float))

    # ---- Step 3: combine ----
    # If top10 fully missing AND sector proxy succeeds, treat sector as
    # the entire NAV move (residual_ratio = 1.0).
    if top10_part_ok:
        residual_ratio = max(0.0, 1.0 - top10_total_ratio / 100.0)
    else:
        residual_ratio = 1.0

    if sector_part_ok:
        sector_contribution = residual_ratio * float(sector_weighted_pct)
    else:
        sector_contribution = 0.0

    combined_pct = top10_weighted_pct + sector_contribution

    if not top10_part_ok and not sector_part_ok:
        return {
            "code": code,
            "error": "both_top10_and_sector_proxy_unavailable",
            "top10_error": top10_error,
            "sector_mode": sector_mode,
            "latest_nav": float(latest_nav),
            "latest_date": latest_date,
            "_source": source,
        }

    estimated_nav = float(latest_nav) * (1.0 + combined_pct / 100.0)

    if top10_part_ok and sector_part_ok:
        method = "top10+sector"
    elif top10_part_ok:
        method = "top10_only"
    else:
        method = "sector_only"

    coverage_pct = top10_total_ratio + (residual_ratio * 100.0 if sector_part_ok else 0.0)

    return {
        "code": code,
        "latest_nav": float(latest_nav),
        "latest_date": latest_date,
        "report_period": report_period,
        "top10_count": len(top10),
        "top10_resolved": len(top10_details),
        "top10_unresolved": top10_unresolved,
        "top10_error": top10_error,
        "top10_source": top10_source,
        "total_top10_ratio_pct": round(top10_total_ratio, 2),
        "top10_weighted_pct": round(top10_weighted_pct, 4),
        # legacy field for backward-compat (existing closing_brief.py references this name)
        "weighted_stock_pct": round(top10_weighted_pct, 4),
        "sector_mode": sector_mode,
        "sector_source_used": sector_source_used,
        "sector_chain_attempts": sector_chain_attempts,
        "sector_weighted_pct": (
            round(float(sector_weighted_pct), 4) if sector_part_ok else None
        ),
        "sector_contribution_pct": round(sector_contribution, 4),
        "sector_details": sector_details,
        "residual_ratio_pct": round(residual_ratio * 100.0, 2),
        "combined_pct": round(combined_pct, 4),
        "estimated_nav_today": round(estimated_nav, 4),
        "estimation_method": method,
        "top10_coverage_pct": round(top10_total_ratio, 2),
        "total_coverage_pct": round(coverage_pct, 2),
        "details": top10_details,
        "_note": (
            "估算法：top10_part = SUM(top10 stk_mkv_ratio/100 * realtime change_pct)；"
            "sector_proxy_part = (1 - top10_total_ratio) * SUM(行业占比 * 行业指数 pct_change)。"
            "综合 = top10_part + sector_proxy_part。覆盖率 = top10_ratio + 残余比例（若 proxy 命中）。"
            "受现金 / 估值汇率 / 申报频度影响，仅作触发位逼近度参考，不能替代官方公布净值。"
        ),
        "_source": source,
    }


# ============================================================================
# a-stock-data 直连封装 (2026-06-09): 3 个 fin-data 没有覆盖的独家端点
# ----------------------------------------------------------------------------
# 1) ths_hot_stocks_today() — 同花顺当日强势股 + 题材归因 reason tags（零鉴权 73ms）
# 2) em_slist_sectors(code) — 东财个股板块/概念归属（行业+概念+地域混合，零鉴权）
# 3) em_holder_number(code) — 东财股东户数变化（季度，户均持股 + 环比，价值投资硬信号）
# ----------------------------------------------------------------------------
# 来源：/root/workspace/a-stock-data/SKILL.md §3.1 / §3.3 / §4.3
# 不走 fin-data 转发——本地直接 requests；零鉴权但需节流防封 IP。
# 所有 wrapper 失败时返回带 error 字段的 dict，绝不 raise，保证调用方 graceful fallback.
# ============================================================================

import random  # noqa: E402

_ASTOCK_UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36"
_THS_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) Chrome/117.0.0.0 Safari/537.36"

# 东财节流（与 a-stock-data SKILL.md 一致：≥1s/请求 + 抖动）
_EM_SESSION_PT = None  # 延迟初始化，避免 requests 在导入时缺失
_EM_MIN_INTERVAL_PT = 1.0
_em_last_call_pt = [0.0]


def _em_get_pt(url: str, params: dict | None = None, headers: dict | None = None,
               timeout: int = 15):
    """portfolio-tracker 专用东财节流请求（防封 IP，与 a-stock-data 一致逻辑）。"""
    global _EM_SESSION_PT
    try:
        import requests  # type: ignore
    except ImportError as exc:
        raise RuntimeError(f"requests not installed: {exc}")
    if _EM_SESSION_PT is None:
        _EM_SESSION_PT = requests.Session()
        _EM_SESSION_PT.headers.update({"User-Agent": _ASTOCK_UA})
    wait = _EM_MIN_INTERVAL_PT - (time.time() - _em_last_call_pt[0])
    if wait > 0:
        time.sleep(wait + random.uniform(0.1, 0.5))
    try:
        return _EM_SESSION_PT.get(url, params=params, headers=headers, timeout=timeout)
    finally:
        _em_last_call_pt[0] = time.time()


# 简单 TTL 缓存：当日强势股一天拉一次就够（pricing volatility 小，list 变动慢）
_THS_HOT_CACHE: dict = {}  # date_str -> (timestamp, result)
_THS_HOT_TTL_SEC = 3600  # 1h
_SLIST_CACHE: dict = {}  # code -> (timestamp, result)
_SLIST_TTL_SEC = 3600  # 1h
_HOLDER_CACHE: dict = {}  # code -> (timestamp, result)
_HOLDER_TTL_SEC = 6 * 3600  # 6h（季度数据，TTL 长）


def ths_hot_stocks_today(date_str: str | None = None) -> dict:
    """同花顺当日强势股 + 题材归因 reason tags（独家，零鉴权）。

    Args:
        date_str: 'YYYY-MM-DD' 或 None=今天。

    Returns:
        成功 (永不 raise)：
            {
              "date": "2026-06-09",
              "count": 142,
              "stocks": [
                {"code": "000608", "name": "阳光股份",
                 "reason_tags": "数字科技+商业运营+摘帽",
                 "market": "深"},
                ...
              ],
              "_source": "ths_hot"
            }
        失败：{"date": ..., "error": "...", "stocks": [], "_source": "ths_hot"}

    Notes:
        - 同花顺当日强势股 ~125 只，含人工运营的题材标签 (reason)
        - 缓存 1h（同一交易日内拉一次即可）
        - SKILL.md §3.1 字段说明：reason 是核心字段（题材归因 tags）
    """
    from datetime import date as _date
    if date_str is None:
        date_str = _date.today().strftime("%Y-%m-%d")

    # cache hit
    if date_str in _THS_HOT_CACHE:
        ts, cached = _THS_HOT_CACHE[date_str]
        if time.time() - ts < _THS_HOT_TTL_SEC:
            return cached

    url = (
        f"http://zx.10jqka.com.cn/event/api/getharden/"
        f"date/{date_str}/orderby/date/orderway/desc/charset/GBK/"
    )
    headers = {"User-Agent": _THS_UA}
    try:
        import requests  # type: ignore
        r = requests.get(url, headers=headers, timeout=10)
        data = r.json()
    except Exception as exc:  # noqa: BLE001
        return {"date": date_str, "error": f"http_or_json_failed: {exc}", "stocks": [], "_source": "ths_hot"}

    if data.get("errocode", 0) != 0:
        return {
            "date": date_str,
            "error": f"errocode={data.get('errocode')} msg={data.get('errormsg', '')}",
            "stocks": [],
            "_source": "ths_hot",
        }

    rows = data.get("data") or []
    stocks = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        stocks.append({
            "code": r.get("code", ""),
            "name": r.get("name", ""),
            "reason_tags": r.get("reason", ""),
            "market": r.get("market", ""),
        })

    result = {
        "date": date_str,
        "count": len(stocks),
        "stocks": stocks,
        "_source": "ths_hot",
    }
    _THS_HOT_CACHE[date_str] = (time.time(), result)
    return result


def em_slist_sectors(code: str) -> dict:
    """东财个股板块/概念归属（行业 + 概念 + 地域混合，一次请求拿全，独家，零鉴权）。

    Args:
        code: 6 位股票代码（如 "000426" / "600519"）

    Returns:
        成功（永不 raise）：
            {
              "code": "000426",
              "total": 16,
              "sectors": [
                {"name": "白银", "bk_code": "BK1616",
                 "pct": 2.45, "leader": "兴业银锡"},
                ...
              ],
              "concept_tags": ["白银", "贵金属", ...],  # 板块名快捷列表
              "_source": "em_slist"
            }
        失败：{"code": ..., "error": "...", "sectors": [], "concept_tags": [], "_source": "em_slist"}

    Notes:
        - 东财不区分行业/概念/地域类型（混在一个列表）
        - 板块名自解释（白酒Ⅲ=行业 / 贵州板块=地域 / 酿酒概念=概念）
        - 每个板块附 BK 码 + 当日涨跌幅 + 板块龙头股
        - 缓存 1h
        - SKILL.md §3.3：百度 PAE getrelatedblock 已失效 → 东财 slist 替换
    """
    bare = (code or "").split(".")[0].zfill(6) if code else ""
    if not bare or len(bare) != 6:
        return {
            "code": code, "error": "invalid_code", "sectors": [],
            "concept_tags": [], "_source": "em_slist",
        }

    # cache hit
    if bare in _SLIST_CACHE:
        ts, cached = _SLIST_CACHE[bare]
        if time.time() - ts < _SLIST_TTL_SEC:
            return cached

    market_code = 1 if bare.startswith("6") else 0
    params = {
        "fltt": "2", "invt": "2",
        "secid": f"{market_code}.{bare}",
        "spt": "3", "pi": "0", "pz": "200", "po": "1",
        "fields": "f12,f14,f3,f128",
    }
    headers = {"Referer": "https://quote.eastmoney.com/"}
    try:
        r = _em_get_pt(
            "https://push2.eastmoney.com/api/qt/slist/get",
            params=params, headers=headers, timeout=15,
        )
        d = r.json()
    except Exception as exc:  # noqa: BLE001
        return {
            "code": bare, "error": f"em_slist_failed: {exc}",
            "sectors": [], "concept_tags": [], "_source": "em_slist",
        }

    diff = (d.get("data") or {}).get("diff") or {}
    items = diff.values() if isinstance(diff, dict) else diff
    sectors = []
    for it in items:
        if not isinstance(it, dict):
            continue
        sectors.append({
            "name": it.get("f14", ""),
            "bk_code": it.get("f12", ""),
            "pct": it.get("f3", ""),
            "leader": it.get("f128", ""),
        })

    result = {
        "code": bare,
        "total": len(sectors),
        "sectors": sectors,
        "concept_tags": [s["name"] for s in sectors],
        "_source": "em_slist",
    }
    _SLIST_CACHE[bare] = (time.time(), result)
    return result


def em_holder_number(code: str, periods: int = 8) -> dict:
    """东财股东户数变化（季度历史，独家，价值投资硬信号）。

    Args:
        code: 6 位股票代码（如 "600988"）
        periods: 拉取最近几期（默认 8 期 ≈ 2 年）

    Returns:
        成功（永不 raise）：
            {
              "code": "600519",
              "history": [
                {"date": "2026-03-31",
                 "holder_num": 243159,         # 股东户数（A 股）
                 "qoq_pct": -4.98,             # 户数环比%（负=减少=集中信号）
                 "avg_shares": 5150,           # 户均流通股数（股）
                 "avg_shares_qoq_pct": 5.25,   # 户均持股环比%（正=集中）
                 "avg_hold_amt": 1234567.0},   # 户均持股市值（元）
                ...（最多 periods 期，按时间倒序）
              ],
              "_source": "em_holder"
            }
        失败：{"code": ..., "error": "...", "history": [], "_source": "em_holder"}

    Notes:
        - **主力吸筹信号**：户数 qoq_pct < 0（户数减少）+ avg_shares_qoq_pct > 0（户均持股升）
          = 筹码集中 = 长线吸筹 ✅
        - 优先用 RPT_F10_EH_HOLDERNUM（F10 历史报表，~12 期回看）
        - SKILL.md §4.3 只给了 LATEST 报表（只 1 期），本封装用 F10 接口取历史
        - 缓存 6h（季度数据 TTL 长）
    """
    bare = (code or "").split(".")[0].zfill(6) if code else ""
    if not bare or len(bare) != 6:
        return {"code": code, "error": "invalid_code", "history": [], "_source": "em_holder"}

    # cache hit
    cache_key = f"{bare}_{periods}"
    if cache_key in _HOLDER_CACHE:
        ts, cached = _HOLDER_CACHE[cache_key]
        if time.time() - ts < _HOLDER_TTL_SEC:
            return cached

    # 用 RPT_F10_EH_HOLDERNUM（带 AVG_FREE_SHARES 字段 + 历史 ~12 期）
    params = {
        "reportName": "RPT_F10_EH_HOLDERNUM",
        "columns": "ALL",
        "filter": f'(SECURITY_CODE="{bare}")',
        "pageNumber": "1",
        "pageSize": str(periods),
        "sortColumns": "END_DATE",
        "sortTypes": "-1",
        "source": "WEB",
        "client": "WEB",
    }
    try:
        r = _em_get_pt(
            "https://datacenter-web.eastmoney.com/api/data/v1/get",
            params=params, timeout=15,
        )
        d = r.json()
    except Exception as exc:  # noqa: BLE001
        return {"code": bare, "error": f"em_holder_failed: {exc}", "history": [], "_source": "em_holder"}

    data = []
    if d.get("result") and d["result"].get("data"):
        data = d["result"]["data"]

    history = []
    for row in data:
        if not isinstance(row, dict):
            continue
        history.append({
            "date": str(row.get("END_DATE", ""))[:10],
            # HOLDER_TOTAL_NUM 是 A+B+H 全部；HOLDER_A_NUM 仅 A 股
            "holder_num": row.get("HOLDER_TOTAL_NUM") or row.get("HOLDER_A_NUM"),
            "qoq_pct": row.get("TOTAL_NUM_RATIO") or row.get("HOLDER_ANUM_RATIO"),
            "avg_shares": row.get("AVG_FREE_SHARES"),
            "avg_shares_qoq_pct": row.get("AVG_FREESHARES_RATIO"),
            "avg_hold_amt": row.get("AVG_HOLD_AMT"),
        })

    result = {
        "code": bare,
        "history": history,
        "_source": "em_holder",
    }
    _HOLDER_CACHE[cache_key] = (time.time(), result)
    return result


# ============================================================================
# 资金流向 wrappers (2026-06-09)：南北向 + 板块 + 主力净流入
# ----------------------------------------------------------------------------
# capital_flow_north_south(days=5) — 沪深港通 5 日趋势（北向 top10 成交 + 南向日数据）
# capital_flow_sector_today()       — 行业板块 top5 涨/跌 + EM 主力净流入（graceful 502）
# capital_flow_concept_today()      — 同花顺优品题材 (fin-data topics) + EM 概念
# capital_flow_for_holding(ts_code) — 个股主力净流入预警（已有 aspd/moneyflow/daily120）
# ----------------------------------------------------------------------------
# 数据源：
#   - fin-data /api/v1/composite/market-dossier (汇总：hsgt_north + sector_top + topics)
#   - fin-data /api/v1/findata/hk/ggt/daily      (南向 buy/sell 总量，亿元)
#   - fin-data /api/v1/findata/flow/hsgt/top10   (北向 top10 5d, 净额字段可能为 null)
#   - fin-data /api/v1/findata/hk/ggt/top10      (南向 top10 含 sh_net/sz_net)
#   - EM push2 m:90+t:2 (行业 主力净流入，best-effort，可能 502)
#
# 严格 graceful：所有 wrapper 失败时返回 {error: ...}，绝不 raise
# ============================================================================


def _annotate_trade_date(market: str, obj: dict) -> dict:
    """给一个含 trade_date 的 dict 就地注入 _date_md + _t_label（基于交易日历）。

    market: "ASH" / "HK" / "US"。无 trade_date 或注入失败时静默 noop。
    依赖 trading_date 模块——失败时不影响调用方。
    """
    if not isinstance(obj, dict):
        return obj
    td = obj.get("trade_date")
    if not (isinstance(td, str) and len(td) == 8 and td.isdigit()):
        return obj
    try:
        from trading_date import format_md, label_for_date
        obj["_date_md"] = format_md(td)
        obj["_t_label"] = label_for_date(market, td)
    except Exception:
        pass
    return obj


def capital_flow_north_south(days: int = 5, end_yyyymmdd: str | None = None) -> dict:
    """南北向资金近 N 个交易日趋势。

    Args:
        days: 拉取最近 N 天（默认 5）。
        end_yyyymmdd: 终止日，默认今天。

    Returns:
        {
          "north": {
            "today": {trade_date, top10_total_amount_yi, sh_top10_yi, sz_top10_yi,
                      top_stocks: [{ts_code, name, amount_yi, market}]},
            "history": [{trade_date, top10_total_amount_yi}, ...]  # 最近 days 个交易日
          },
          "south": {
            "today": {trade_date, buy_yi, sell_yi, net_yi},
            "history": [{trade_date, buy_yi, sell_yi, net_yi}, ...],
            "cumulative_net_yi": float  # N 日净累计
          },
          "_source": ...
        }
    """
    if end_yyyymmdd is None:
        end_yyyymmdd = yyyymmdd()
    start = _days_back_yyyymmdd(end_yyyymmdd, days * 3)  # 加 buffer 防节假日

    out: dict = {"north": {}, "south": {}, "_source": "fin-data hsgt + ggt"}

    # === 北向：先拿真实净买金额（tushare moneyflow_hsgt），再补 top10 成交结构 ===
    net_today, net_status = _tushare_moneyflow_hsgt(end_yyyymmdd)
    if net_today:
        out["north"]["net_today"] = _annotate_trade_date("ASH", {
            "trade_date": net_today["trade_date"],
            "net_amount_yi": net_today.get("north_money_yi"),  # 北向净买
            "hgt_yi": net_today.get("hgt_yi"),                  # 沪股通净买
            "sgt_yi": net_today.get("sgt_yi"),                  # 深股通净买
            "_source_used": "tushare_moneyflow_hsgt",
        })
    else:
        out["north"]["net_today"] = {"error": f"moneyflow_hsgt: {net_status}"}

    # 今日北向 top10 汇总（成交额，用于看大单结构）— 从 market-dossier 抽取
    try:
        md = query_fin_data("/api/v1/composite/market-dossier", {"trade_date": end_yyyymmdd})
        hsgt = md.get("hsgt_north") if isinstance(md, dict) else None
        if isinstance(hsgt, dict):
            out["north"]["today"] = _annotate_trade_date("ASH", {
                "trade_date": hsgt.get("trade_date"),
                "top10_total_amount_yi": round((hsgt.get("top10_total_amount") or 0) / 1e8, 2),
                "sh_top10_yi": round((hsgt.get("sh_top10_amount") or 0) / 1e8, 2),
                "sz_top10_yi": round((hsgt.get("sz_top10_amount") or 0) / 1e8, 2),
                "top_stocks": [
                    {
                        "ts_code": s.get("ts_code"),
                        "name": s.get("name"),
                        "amount_yi": round((s.get("amount") or 0) / 1e8, 2),
                        "market": s.get("market"),
                    }
                    for s in (hsgt.get("top_stocks") or [])
                ],
                "_note": hsgt.get("_note") or "amount 是 top10 成交额（非净买，净买看 net_today.net_amount_yi）",
            })
        else:
            out["north"]["today"] = {"error": "no_hsgt_north_in_market_dossier"}
    except Exception as exc:  # noqa: BLE001
        out["north"]["today"] = {"error": f"market_dossier_failed: {exc}"}

    # 北向 top10 历史聚合（hsgt/top10 必须按 trade_date 单日查询）
    try:
        # 先拿最近 days*2 个交易日
        cal = query_fin_data(
            "/api/v1/findata/stock/trade-cal",
            {"start_date": start, "end_date": end_yyyymmdd},
        )
        open_dates = sorted(
            [c["cal_date"] for c in (cal.get("items") or []) if c.get("is_open")],
            reverse=True,
        )[:days]
        north_hist: list[dict] = []
        for td in open_dates:
            entry: dict = {"trade_date": td}
            # 真实北向净买（tushare moneyflow_hsgt）
            day_net, day_net_status = _tushare_moneyflow_hsgt(td)
            if day_net:
                entry["net_amount_yi"] = day_net.get("north_money_yi")
            else:
                entry["net_amount_error"] = day_net_status
            # top10 成交结构（保留兼容）
            try:
                day_payload = query_fin_data(
                    "/api/v1/findata/flow/hsgt/top10",
                    {"trade_date": td, "limit": 20},
                )
                items = day_payload.get("items") or []
                total = sum(
                    float(it.get("amount") or 0)
                    for it in items
                    if isinstance(it, dict) and isinstance(it.get("amount"), (int, float))
                )
                entry["top10_total_amount_yi"] = round(total / 1e8, 2)
                entry["stocks_count"] = len(items)
            except Exception as exc:  # noqa: BLE001
                entry["top10_error"] = str(exc)
            _annotate_trade_date("ASH", entry)
            north_hist.append(entry)
        out["north"]["history"] = north_hist
        # 5 日累计净买
        cum = sum(
            h["net_amount_yi"] for h in north_hist
            if isinstance(h.get("net_amount_yi"), (int, float))
        )
        out["north"]["cumulative_net_yi"] = round(cum, 2)
    except Exception as exc:  # noqa: BLE001
        out["north"]["history"] = [{"error": f"hsgt_top10_history_failed: {exc}"}]

    # === 南向 ggt/daily ===
    try:
        s_payload = query_fin_data(
            "/api/v1/findata/hk/ggt/daily",
            {"start_date": start, "end_date": end_yyyymmdd, "limit": days + 2},
        )
        s_items = s_payload.get("items") or []
        # 按 trade_date DESC 排序保险
        s_items_sorted = sorted(s_items, key=lambda x: x.get("trade_date", ""), reverse=True)[:days]
        south_hist = []
        for it in s_items_sorted:
            b = it.get("buy_amount") or 0
            s = it.get("sell_amount") or 0
            entry = {
                "trade_date": it.get("trade_date"),
                "buy_yi": round(float(b), 2),
                "sell_yi": round(float(s), 2),
                "net_yi": round(float(b) - float(s), 2),
            }
            _annotate_trade_date("HK", entry)
            south_hist.append(entry)
        if south_hist:
            out["south"]["today"] = south_hist[0]
            out["south"]["history"] = south_hist
            out["south"]["cumulative_net_yi"] = round(
                sum(h["net_yi"] for h in south_hist if isinstance(h.get("net_yi"), (int, float))), 2
            )
        else:
            out["south"]["error"] = "no_ggt_daily_items"
    except Exception as exc:  # noqa: BLE001
        out["south"]["error"] = f"ggt_daily_failed: {exc}"

    # === 南向 top10（用于风向判断）===
    try:
        s_top = query_fin_data(
            "/api/v1/findata/hk/ggt/top10", {"trade_date": end_yyyymmdd, "limit": 30}
        )
        items = s_top.get("items") or []
        # 同一只股可能有 market_type=2 (沪) 和 4 (深) 两行，合并 net_amount
        merged: dict = {}
        for it in items:
            if not isinstance(it, dict):
                continue
            tsc = it.get("ts_code")
            if not tsc:
                continue
            agg = merged.setdefault(tsc, {
                "ts_code": tsc, "name": it.get("name"), "close": it.get("close"),
                "p_change": it.get("p_change"), "rank": it.get("rank"),
                "sh_net": 0.0, "sz_net": 0.0,
            })
            shn = it.get("sh_net_amount") or 0
            szn = it.get("sz_net_amount") or 0
            if isinstance(shn, (int, float)):
                agg["sh_net"] += float(shn)
            if isinstance(szn, (int, float)):
                agg["sz_net"] += float(szn)
        # 按总净额排序
        merged_list = []
        for v in merged.values():
            total = v["sh_net"] + v["sz_net"]
            merged_list.append({
                "ts_code": v["ts_code"],
                "name": v["name"],
                "close": v["close"],
                "p_change": v["p_change"],
                "rank": v["rank"],
                "net_amount_yi": round(total / 1e8, 3),
            })
        merged_list.sort(key=lambda x: x.get("net_amount_yi", 0), reverse=True)
        out["south"]["top10_today"] = merged_list[:10]
    except Exception as exc:  # noqa: BLE001
        out["south"]["top10_today"] = {"error": f"ggt_top10_failed: {exc}"}

    return out


def capital_flow_sector_today(end_yyyymmdd: str | None = None) -> dict:
    """当日行业板块资金流。

    优先用 fin-data composite/market-dossier.sector_top（SW 一级，pct_chg top/bottom 5）。
    叠加 EM push2 m:90+t:2 主力净流入 top/bottom（best-effort，可能 502/被封）。

    Returns:
        {
          "trade_date": "...",
          "top5_up_pct": [{name, code, pct, close, leader, leader_change}],
          "top5_down_pct": [...],
          "top5_main_inflow": [{name, code, pct, main_inflow_yi, inflow_ratio_pct, leader}]?,
          "top5_main_outflow": [...]?,
          "_em_status": "ok"|"unavailable",
          "_source": ...
        }
    """
    if end_yyyymmdd is None:
        end_yyyymmdd = yyyymmdd()
    out: dict = {"trade_date": end_yyyymmdd, "_source": "fin-data + EM (best-effort)"}
    _annotate_trade_date("ASH", out)

    # === 涨跌幅 top5（SW 一级，from market-dossier）===
    try:
        md = query_fin_data("/api/v1/composite/market-dossier", {"trade_date": end_yyyymmdd})
        st = md.get("sector_top") if isinstance(md, dict) else None
        if isinstance(st, dict):
            out["top5_up_pct"] = st.get("top5_up") or []
            out["top5_down_pct"] = st.get("top5_down") or []
            out["total_sectors"] = st.get("total_sectors")
    except Exception as exc:  # noqa: BLE001
        out["sector_top_error"] = str(exc)

    # === 主力净流入 top5（多源退避：EM push2 → Tushare moneyflow_ind_dc）===
    em_top_in, em_top_out, em_status = _em_industry_moneyflow(top_n=5)
    source_used = "em_push2"
    if em_top_in is None:
        # 回退到 tushare 东财板块
        ts_in, ts_out, ts_status = _tushare_industry_moneyflow_dc(end_yyyymmdd, top_n=5)
        if ts_in is not None:
            em_top_in, em_top_out, em_status = ts_in, ts_out, "ok_tushare"
            source_used = "tushare_moneyflow_ind_dc"
        else:
            source_used = f"none (em={em_status}, tushare={ts_status})"

    if em_top_in is not None:
        out["top5_main_inflow"] = em_top_in
        out["top5_main_outflow"] = em_top_out
    out["_em_status"] = em_status
    out["_source_used"] = source_used

    # === 同花顺双源（2026-06-10 新增）：与 DC 板块榜对照做共识 ===
    try:
        ths_in, ths_out, ths_status = _tushare_industry_moneyflow_ths(end_yyyymmdd, top_n=5)
        if ths_in is not None:
            out["top5_main_inflow_ths"] = ths_in
            out["top5_main_outflow_ths"] = ths_out
        out["_ths_status"] = ths_status
        # 共识：两边都进 top5 = 🟢，仅一边 = 🟡，反向 = 🔴
        if em_top_in and ths_in:
            dc_names = {x.get("name") for x in em_top_in}
            ths_names = {x.get("name") for x in ths_in}
            consensus = list(dc_names & ths_names)
            out["consensus_inflow_industries"] = consensus  # 双源共识高置信
    except Exception as exc:  # noqa: BLE001
        out["_ths_error"] = str(exc)

    return out


def capital_flow_concept_today(end_yyyymmdd: str | None = None) -> dict:
    """当日概念板块（题材）资金流。

    优先 fin-data composite/market-dossier.topics（同花顺优品题材，含 drive_logic）。
    叠加 EM push2 m:90+t:3 概念主力净流入（best-effort，目前 502）。

    Returns:
        {
          "trade_date": "...",
          "topics": [{plate_name, parent, level, constituents, drive_logic}, ...],
          "top5_concept_inflow": [{name, code, pct, main_inflow_yi, leader}]?,
          "_em_status": "ok"|"unavailable",
        }
    """
    if end_yyyymmdd is None:
        end_yyyymmdd = yyyymmdd()
    out: dict = {"trade_date": end_yyyymmdd, "_source": "fin-data topics + EM concept (best-effort)"}
    _annotate_trade_date("ASH", out)

    # === topics（同花顺）===
    try:
        md = query_fin_data("/api/v1/composite/market-dossier", {"trade_date": end_yyyymmdd})
        topics = md.get("topics") if isinstance(md, dict) else None
        if isinstance(topics, dict):
            items = topics.get("items") or []
            out["topics"] = [
                {
                    "plate_name": t.get("plate_name"),
                    "parent": t.get("parent"),
                    "level": t.get("level"),
                    "constituents": t.get("constituents"),
                    "drive_logic": (t.get("drive_logic") or "")[:300],  # 限制 300 字
                }
                for t in items
            ]
    except Exception as exc:  # noqa: BLE001
        out["topics_error"] = str(exc)

    # === 概念主力净流入（多源退避：EM push2 → Tushare moneyflow_ind_dc concept）===
    em_top_in, em_top_out, em_status = _em_concept_moneyflow(top_n=5)
    source_used = "em_push2"
    if em_top_in is None:
        ts_in, ts_out, ts_status = _tushare_concept_moneyflow_dc(end_yyyymmdd, top_n=5)
        if ts_in is not None:
            em_top_in, em_top_out, em_status = ts_in, ts_out, "ok_tushare"
            source_used = "tushare_moneyflow_ind_dc_concept"
        else:
            source_used = f"none (em={em_status}, tushare={ts_status})"

    if em_top_in is not None:
        out["top5_concept_inflow"] = em_top_in
        out["top5_concept_outflow"] = em_top_out
    out["_em_status"] = em_status
    out["_source_used"] = source_used

    # === 同花顺概念双源（2026-06-10 新增）===
    try:
        ths_in, ths_out, ths_status = _tushare_concept_moneyflow_ths(end_yyyymmdd, top_n=5)
        if ths_in is not None:
            out["top5_concept_inflow_ths"] = ths_in
            out["top5_concept_outflow_ths"] = ths_out
        out["_ths_status"] = ths_status
        if em_top_in and ths_in:
            dc_names = {x.get("name") for x in em_top_in}
            ths_names = {x.get("name") for x in ths_in}
            out["consensus_inflow_concepts"] = list(dc_names & ths_names)
    except Exception as exc:  # noqa: BLE001
        out["_ths_error"] = str(exc)

    return out


def capital_flow_market_today(end_yyyymmdd: str | None = None) -> dict:
    """全市场主力资金（2026-06-10 新增）。

    返回大盘 A 股主力净流入（含超大单 / 大单 / 中单 / 小单分项），单位**亿元**。
    用于收盘简报判读"今天上涨是机构推动还是抢跑"。
    """
    if end_yyyymmdd is None:
        end_yyyymmdd = yyyymmdd()
    data, status = _tushare_market_moneyflow_dc(end_yyyymmdd)
    if data is None:
        out = {"error": status, "trade_date": end_yyyymmdd, "_source": "tushare_moneyflow_mkt_dc"}
        _annotate_trade_date("ASH", out)
        return out
    data["_source"] = "tushare_moneyflow_mkt_dc"
    _annotate_trade_date("ASH", data)

    # 提示风格判读
    main = data.get("main_net_yi") or 0
    elg = data.get("elg_net_yi") or 0
    md = data.get("md_net_yi") or 0
    if main > 0 and elg > 0 and md < 0:
        data["style_hint"] = "超大单主导推高、中小单出货（机构买、散户抛）"
    elif main < 0 and elg < 0:
        data["style_hint"] = "机构资金净流出"
    elif main > 0 and elg < 0:
        data["style_hint"] = "中小单推涨但机构净流出（抢跑风险）"
    elif abs(main) < 50:
        data["style_hint"] = "全市场资金面分歧、净流入接近零"
    else:
        data["style_hint"] = ""
    return data


def capital_flow_for_holdings(codes: list[str]) -> dict:
    """持仓个股主力净流入预警（基于 aspd/moneyflow/daily120）。

    Args:
        codes: list of 6-digit codes 或带 .SH/.SZ 后缀的代码。

    Returns:
        {
          "items": [
            {
              "code": "000426",
              "name": "兴业银锡",
              "latest_date": "2026-06-09",
              "main_net_yi_today": -0.4,        # 今日主力净流入（亿元）
              "main_net_yi_5d": 1.2,            # 5日主力累计净流入
              "main_net_yi_20d": -0.8,          # 20日累计
              "flag": "🟢/🟡/🔴",                # 单日 > 0.5 亿净流出=🔴
              "alert": "..."?
            },
            ...
          ],
          "alerts": [...]  # 出现红灯的持仓
        }
    """
    items_out = []
    alerts = []

    # 预算回溯窗口（覆盖 20 个交易日 + 节假日 buffer）
    end_yyyymmdd = yyyymmdd()
    start_yyyymmdd = _days_back_yyyymmdd(end_yyyymmdd, 60)

    for code in codes:
        bare = (code or "").split(".")[0].zfill(6) if code else ""
        if not bare or len(bare) != 6:
            continue

        source_used = "aspd_em_daily120"
        records_sorted: list[dict] = []
        unit_divisor = 1e8  # aspd 主力流单位是元
        main_field_keys = ("main_net", "main_net_inflow", "netamount")

        # 主源：aspd push2his（可能 502）
        primary_err = None
        try:
            payload = query_fin_data("/api/v1/aspd/moneyflow/daily120", {"code": bare})
            if isinstance(payload, dict):
                if payload.get("error"):
                    primary_err = payload.get("error")
                else:
                    records = payload.get("items") or payload.get("data") or payload.get("records") or []
                    if records:
                        try:
                            records_sorted = sorted(
                                records,
                                key=lambda x: x.get("date") or x.get("trade_date") or "",
                                reverse=True,
                            )
                        except Exception:  # noqa: BLE001
                            records_sorted = records
        except Exception as exc:  # noqa: BLE001
            primary_err = f"http_fail: {exc}"

        # 回退：tushare moneyflow_dc（东财个股资金流，net_amount 单位 万元）
        if not records_sorted:
            ts_code = _resolve_ts_code(bare)
            ts_rows, ts_status = _tushare_stock_moneyflow_dc(
                ts_code, start_yyyymmdd, end_yyyymmdd,
            )
            if ts_rows:
                # tushare 已 DESC by trade_date
                # 字段对齐：net_amount 是元… 等等，moneyflow_dc 返回单位 万元
                # 重新构造统一形状：record["main_net"] 单位 元（按 ×1e4 转换）
                records_sorted = []
                for r in ts_rows:
                    if not isinstance(r, dict):
                        continue
                    na = r.get("net_amount")
                    if isinstance(na, (int, float)):
                        records_sorted.append({
                            "trade_date": r.get("trade_date"),
                            "main_net": float(na) * 1e4,  # 万元→元
                            "_ts_extra": {
                                "pct_change": r.get("pct_change"),
                                "close": r.get("close"),
                                "elg": r.get("buy_elg_amount"),
                                "lg": r.get("buy_lg_amount"),
                            },
                        })
                source_used = "tushare_moneyflow_dc"
            else:
                # 三级后备：Tushare 官方 moneyflow（沪深京三所，net_mf_amount 单位万元）
                official_rows, official_status = _tushare_stock_moneyflow_official(
                    ts_code, start_yyyymmdd, end_yyyymmdd,
                )
                if official_rows:
                    records_sorted = []
                    for r in official_rows:
                        # main_net_yi_today 已经是亿元
                        yi = r.get("main_net_yi_today")
                        if isinstance(yi, (int, float)):
                            records_sorted.append({
                                "trade_date": r.get("trade_date"),
                                "main_net": float(yi) * 1e8,  # 亿→元
                                "_official": True,
                            })
                    source_used = "tushare_moneyflow_official"
                else:
                    items_out.append({
                        "code": bare,
                        "error": "all_sources_failed",
                        "primary_err": primary_err,
                        "tushare_dc_status": ts_status,
                        "tushare_official_status": official_status,
                        "_source_used": "none",
                    })
                    continue

        if not records_sorted:
            items_out.append({"code": bare, "error": primary_err or "no_records", "_source_used": "none"})
            continue

        latest = records_sorted[0]
        main_today = None
        for k in main_field_keys:
            if isinstance(latest.get(k), (int, float)):
                main_today = latest[k]
                break
        main_today_yi = float(main_today) / unit_divisor if isinstance(main_today, (int, float)) else None

        def _sum_main(days_n: int) -> float | None:
            tot = 0.0
            cnt = 0
            for r in records_sorted[:days_n]:
                v = None
                for k in main_field_keys:
                    if isinstance(r.get(k), (int, float)):
                        v = r[k]
                        break
                if v is not None:
                    tot += float(v)
                    cnt += 1
            return round(tot / unit_divisor, 3) if cnt > 0 else None

        flag = "🟢"
        alert_msg = None
        if isinstance(main_today_yi, (int, float)):
            if main_today_yi <= -0.5:
                flag = "🔴"
                alert_msg = f"主力净流出 {abs(main_today_yi):.2f} 亿 (>5000万阈值)"
                alerts.append({"code": bare, "alert": alert_msg, "main_today_yi": main_today_yi})
            elif main_today_yi < -0.2:
                flag = "🟡"
            elif main_today_yi >= 0.5:
                flag = "🟢"

        items_out.append({
            "code": bare,
            "latest_date": latest.get("date") or latest.get("trade_date"),
            "main_net_yi_today": round(main_today_yi, 3) if main_today_yi is not None else None,
            "main_net_yi_5d": _sum_main(5),
            "main_net_yi_20d": _sum_main(20),
            "flag": flag,
            "alert": alert_msg,
            "_source_used": source_used,
        })

    return {"items": items_out, "alerts": alerts}


def capital_flow_weekly_sector_consistency(days: int = 15) -> dict:
    """连续 3 周（~15 个交易日）SW 行业的方向性：累计涨幅 top/bottom。

    用于 weekly_review 的"周资金趋势"段。
    简化版：因为没有逐日 SW 行业净流入，用 SW 一级 5d+5d+5d 累计 pct_chg 作 proxy。

    Returns:
        {
          "window_days": 15,
          "trend_up_industries": [{name, ts_code, cumulative_pct, latest_date}],
          "trend_down_industries": [...],
          "north_5d_top_stocks_frequency": [{ts_code, name, days_in_top10}],
          "_source": ...
        }
    """
    end_yyyymmdd = yyyymmdd()
    start = _days_back_yyyymmdd(end_yyyymmdd, days * 2)  # buffer

    out: dict = {"window_days": days, "_source": "fin-data sw + hsgt_top10"}

    # === SW 一级行业累计涨跌 ===
    try:
        sw = query_fin_data(
            "/api/v1/findata/index/sector/sw",
            {"start_date": start, "end_date": end_yyyymmdd, "limit": 5000},
        )
        items = sw.get("items") or []
        # group by ts_code, sum pct_change
        by_code: dict[str, dict] = {}
        for it in items:
            if not isinstance(it, dict):
                continue
            tsc = it.get("ts_code")
            pct = it.get("pct_change")
            name = it.get("name") or it.get("index_name")
            if tsc and isinstance(pct, (int, float)):
                agg = by_code.setdefault(tsc, {"ts_code": tsc, "name": name, "cum_pct": 0.0, "days": 0, "latest_date": None})
                agg["cum_pct"] += float(pct)
                agg["days"] += 1
                td = it.get("trade_date")
                if td and (not agg["latest_date"] or td > agg["latest_date"]):
                    agg["latest_date"] = td
        rows = list(by_code.values())
        # only keep industries with enough days of data
        rows = [r for r in rows if r["days"] >= max(3, days // 3)]
        rows.sort(key=lambda x: x["cum_pct"], reverse=True)
        out["trend_up_industries"] = [
            {"name": r["name"], "ts_code": r["ts_code"], "cumulative_pct": round(r["cum_pct"], 2),
             "days_covered": r["days"], "latest_date": r["latest_date"]}
            for r in rows[:5]
        ]
        out["trend_down_industries"] = [
            {"name": r["name"], "ts_code": r["ts_code"], "cumulative_pct": round(r["cum_pct"], 2),
             "days_covered": r["days"], "latest_date": r["latest_date"]}
            for r in rows[-5:][::-1]
        ]
    except Exception as exc:  # noqa: BLE001
        out["sw_trend_error"] = str(exc)

    # === 北向 top10 频次（哪些股出现次数最多，体现资金持续偏好）===
    # hsgt/top10 必须按单日查询，循环最近 days 个交易日
    try:
        cal = query_fin_data(
            "/api/v1/findata/stock/trade-cal",
            {"start_date": start, "end_date": end_yyyymmdd},
        )
        open_dates = sorted(
            [c["cal_date"] for c in (cal.get("items") or []) if c.get("is_open")],
            reverse=True,
        )[:days]
        freq: dict[str, dict] = {}
        for td in open_dates:
            try:
                day_p = query_fin_data(
                    "/api/v1/findata/flow/hsgt/top10",
                    {"trade_date": td, "limit": 20},
                )
                for it in day_p.get("items") or []:
                    tsc = it.get("ts_code")
                    if not tsc:
                        continue
                    f = freq.setdefault(tsc, {
                        "ts_code": tsc, "name": it.get("name"),
                        "days": 0, "total_amount_yi": 0.0,
                    })
                    f["days"] += 1
                    amt = it.get("amount") or 0
                    if isinstance(amt, (int, float)):
                        f["total_amount_yi"] += float(amt) / 1e8
            except Exception:  # noqa: BLE001
                continue
        rows = sorted(
            freq.values(),
            key=lambda x: (x["days"], x["total_amount_yi"]),
            reverse=True,
        )
        out["north_top_stocks_frequency"] = [
            {
                "ts_code": r["ts_code"], "name": r["name"],
                "days_in_top10": r["days"],
                "total_amount_yi": round(r["total_amount_yi"], 2),
            }
            for r in rows[:10]
        ]
    except Exception as exc:  # noqa: BLE001
        out["north_freq_error"] = str(exc)

    return out


# ---- 辅助：日期回退 ----
def _days_back_yyyymmdd(end_yyyymmdd: str, n_days: int) -> str:
    try:
        yr, mo, dy = int(end_yyyymmdd[:4]), int(end_yyyymmdd[4:6]), int(end_yyyymmdd[6:8])
    except Exception:  # noqa: BLE001
        return end_yyyymmdd
    secs = time.mktime((yr, mo, dy, 0, 0, 0, 0, 0, 0)) - n_days * 86400
    return time.strftime("%Y%m%d", time.localtime(secs))


# ---- Tushare 直连 fallback (subprocess via fin-data venv) ----
# 用于 EM push2 502 时拿等效数据：
#   - moneyflow_hsgt        北向 net_amount (north_money, south_money)
#   - moneyflow_ind_dc      东财板块主力净流入（行业/概念）— net_amount 单位 元
#   - moneyflow_dc          东财个股资金流（含 buy_elg/lg/md/sm, 单位 万元）
# 不需要重启 fin-data，subprocess 一次性调用。
_TUSHARE_PYTHON = "/root/workspace/ai-agent-platform/services/fin_data/.venv/bin/python"
_TUSHARE_TOKEN_FILE = "/root/workspace/ai-agent-platform/services/fin_data/.env"
_TUSHARE_TOKEN_CACHE: list[str | None] = [None]


def _tushare_token() -> str:
    """优先读 fin-data/.env（authoritative，与服务端一致），env var 只作 fallback。

    历史坑：shell env 的 TUSHARE_TOKEN 可能是历史遗留的旧 token，
    fin-data 自己的 .env 才是真正在用的。
    """
    if _TUSHARE_TOKEN_CACHE[0]:
        return _TUSHARE_TOKEN_CACHE[0]
    tok = ""
    try:
        with open(_TUSHARE_TOKEN_FILE) as f:
            for line in f:
                if line.startswith("TUSHARE_TOKEN="):
                    tok = line.split("=", 1)[1].strip().strip("'\"")
                    break
    except Exception:  # noqa: BLE001
        tok = ""
    if not tok or len(tok) < 30:
        tok = (os.environ.get("TUSHARE_TOKEN") or "").strip().strip("'\"")
    _TUSHARE_TOKEN_CACHE[0] = tok
    return tok


def _tushare_call(api_name: str, **params) -> tuple[list | None, str]:
    """以 subprocess 调用 tushare 接口。返回 (records, status_str)。

    status_str ∈ {'ok', 'no_token', 'no_python', 'empty', 'exception:...'}
    """
    tok = _tushare_token()
    if not tok:
        return None, "no_token"
    if not os.path.exists(_TUSHARE_PYTHON):
        return None, "no_python"
    py_code = (
        "import json, os; "
        "import tushare as ts; "
        "pro = ts.pro_api(os.environ['TUSHARE_TOKEN']); "
        "df = pro." + api_name + "(**" + repr(params) + "); "
        "print(json.dumps(df.to_dict(orient='records'), ensure_ascii=False, default=str))"
    )
    try:
        env = os.environ.copy()
        env["TUSHARE_TOKEN"] = tok
        r = subprocess.run(
            [_TUSHARE_PYTHON, "-c", py_code],
            capture_output=True, text=True, timeout=30, env=env,
        )
    except subprocess.TimeoutExpired:
        return None, "exception:timeout"
    if r.returncode != 0:
        err = (r.stderr or "")[-200:].replace("\n", " ")
        return None, f"exception:rc{r.returncode}:{err}"
    try:
        rows = json.loads(r.stdout)
    except Exception as exc:  # noqa: BLE001
        return None, f"exception:json_parse:{exc}"
    if not isinstance(rows, list):
        return None, "exception:not_list"
    return rows, ("ok" if rows else "empty")


def _em_moneyflow_hsgt(trade_date: str) -> tuple[dict | None, str]:
    """走 fin-data /api/v1/realtime/hsgt 拿北向/南向（东财 datacenter 实测覆盖率优于 Tushare）。

    数据单位已是亿元。Returns: (dict 或 None, status)
    """
    try:
        resp = query_fin_data("/api/v1/realtime/hsgt", {"trade_date": trade_date})
    except Exception as exc:  # noqa: BLE001
        return None, f"em_exception:{exc}"
    if not isinstance(resp, dict):
        return None, "em_bad_resp"
    if not resp.get("success"):
        return None, f"em:{resp.get('error') or 'fail'}"
    return {
        "trade_date": resp.get("trade_date"),
        "north_money_yi": resp.get("north_money_yi"),
        "south_money_yi": resp.get("south_money_yi"),
        "hgt_yi": resp.get("hgt_yi"),
        "sgt_yi": resp.get("sgt_yi"),
        "ggt_ss_yi": resp.get("ggt_sh_yi"),  # 字段名差异：EM 用 ggt_sh，Tushare 用 ggt_ss
        "ggt_sz_yi": resp.get("ggt_sz_yi"),
        "_source": resp.get("source"),
    }, "ok"


def _tushare_moneyflow_hsgt_raw(trade_date: str) -> tuple[dict | None, str]:
    """直接拉 Tushare moneyflow_hsgt（兜底用）。

    单位：百万元（Tushare 官方）。20240105 north_money=1991.75 百万元 = 19.92 亿。
    """
    rows, status = _tushare_call("moneyflow_hsgt", trade_date=trade_date)
    if not rows:
        return None, status
    r = rows[0]
    def _to_yi(v):
        try:
            return round(float(v) / 100.0, 2)
        except Exception:  # noqa: BLE001
            return None
    return {
        "trade_date": r.get("trade_date"),
        "north_money_yi": _to_yi(r.get("north_money")),
        "south_money_yi": _to_yi(r.get("south_money")),
        "hgt_yi": _to_yi(r.get("hgt")),
        "sgt_yi": _to_yi(r.get("sgt")),
        "ggt_ss_yi": _to_yi(r.get("ggt_ss")),
        "ggt_sz_yi": _to_yi(r.get("ggt_sz")),
        "_source": "tushare/moneyflow_hsgt",
    }, "ok"


def _tushare_moneyflow_hsgt(trade_date: str) -> tuple[dict | None, str]:
    """北向 + 南向资金净买（多源 fallback 链）。

    优先级：东财 datacenter（fin-data /realtime/hsgt）→ Tushare moneyflow_hsgt

    Returns: ({trade_date, north_money_yi, south_money_yi, ...}, status)
    """
    # 主源：东财 datacenter
    em_data, em_status = _em_moneyflow_hsgt(trade_date)
    if em_data:
        return em_data, em_status

    # 兜底：Tushare
    ts_data, ts_status = _tushare_moneyflow_hsgt_raw(trade_date)
    if ts_data:
        return ts_data, f"tushare_fallback ({em_status} → {ts_status})"

    return None, f"all_sources_failed (em={em_status}, tushare={ts_status})"


def _tushare_industry_moneyflow_dc(trade_date: str, top_n: int = 5) -> tuple[list | None, list | None, str]:
    """东财行业板块主力净流入。返回 (top_inflow, top_outflow, status)。net_amount 单位元。"""
    rows, status = _tushare_call("moneyflow_ind_dc", trade_date=trade_date, content_type="行业")
    if not rows:
        return None, None, status
    valid = [d for d in rows if isinstance(d.get("net_amount"), (int, float))]
    sorted_in = sorted(valid, key=lambda x: float(x["net_amount"]), reverse=True)

    def _norm(it: dict, sign: int) -> dict:
        return {
            "name": it.get("name"),
            "code": it.get("ts_code"),
            "pct": it.get("pct_change"),
            "main_inflow_yi" if sign > 0 else "main_outflow_yi":
                round(float(it.get("net_amount") or 0) / 1e8, 2),
            "inflow_ratio_pct": it.get("net_amount_rate"),
            "leader": it.get("buy_sm_amount_stock"),
            "rank": it.get("rank"),
        }

    inflow = [_norm(it, 1) for it in sorted_in[:top_n]]
    outflow = [_norm(it, -1) for it in sorted_in[-top_n:][::-1]]
    return inflow, outflow, "ok"


def _tushare_concept_moneyflow_dc(trade_date: str, top_n: int = 5) -> tuple[list | None, list | None, str]:
    """东财概念板块主力净流入。"""
    rows, status = _tushare_call("moneyflow_ind_dc", trade_date=trade_date, content_type="概念")
    if not rows:
        return None, None, status
    valid = [d for d in rows if isinstance(d.get("net_amount"), (int, float))]
    sorted_in = sorted(valid, key=lambda x: float(x["net_amount"]), reverse=True)

    def _norm(it: dict, sign: int) -> dict:
        return {
            "name": it.get("name"),
            "code": it.get("ts_code"),
            "pct": it.get("pct_change"),
            "main_inflow_yi" if sign > 0 else "main_outflow_yi":
                round(float(it.get("net_amount") or 0) / 1e8, 2),
            "inflow_ratio_pct": it.get("net_amount_rate"),
            "leader": it.get("buy_sm_amount_stock"),
            "rank": it.get("rank"),
        }

    return [_norm(it, 1) for it in sorted_in[:top_n]], \
           [_norm(it, -1) for it in sorted_in[-top_n:][::-1]], "ok"


# ---- Tushare moneyflow* 系列扩展（2026-06-10 新增） ----

def _tushare_market_moneyflow_dc(trade_date: str) -> tuple[dict | None, str]:
    """东财全市场主力资金流（含超大单/大单/中单/小单分项）。

    返回单 row 字典，金额单位**元**。关键字段：
      - net_amount        主力净流入
      - net_amount_rate   主力净流入占成交比
      - buy_elg_amount    超大单净额
      - buy_lg_amount     大单净额
      - buy_md_amount     中单净额（通常为负=出货）
      - buy_sm_amount     小单净额
      - close_sh / pct_change_sh / close_sz / pct_change_sz
    """
    rows, status = _tushare_call("moneyflow_mkt_dc", trade_date=trade_date)
    if not rows:
        return None, status
    r = rows[0]
    out = {
        "trade_date": r.get("trade_date"),
        "sh_close": r.get("close_sh"),
        "sh_pct": r.get("pct_change_sh"),
        "sz_close": r.get("close_sz"),
        "sz_pct": r.get("pct_change_sz"),
        "main_net_yi": round(float(r.get("net_amount") or 0) / 1e8, 2),
        "main_net_rate_pct": r.get("net_amount_rate"),
        "elg_net_yi": round(float(r.get("buy_elg_amount") or 0) / 1e8, 2),
        "elg_rate_pct": r.get("buy_elg_amount_rate"),
        "lg_net_yi": round(float(r.get("buy_lg_amount") or 0) / 1e8, 2),
        "lg_rate_pct": r.get("buy_lg_amount_rate"),
        "md_net_yi": round(float(r.get("buy_md_amount") or 0) / 1e8, 2),
        "md_rate_pct": r.get("buy_md_amount_rate"),
        "sm_net_yi": round(float(r.get("buy_sm_amount") or 0) / 1e8, 2),
        "sm_rate_pct": r.get("buy_sm_amount_rate"),
    }
    return out, "ok"


def _tushare_industry_moneyflow_ths(trade_date: str, top_n: int = 5) -> tuple[list | None, list | None, str]:
    """同花顺行业资金流。net_amount 单位**万元**。返回 (top_inflow, top_outflow, status)。"""
    rows, status = _tushare_call("moneyflow_ind_ths", trade_date=trade_date)
    if not rows:
        return None, None, status
    valid = [d for d in rows if isinstance(d.get("net_amount"), (int, float))]
    sorted_in = sorted(valid, key=lambda x: float(x["net_amount"]), reverse=True)

    def _norm(it: dict, sign: int) -> dict:
        # ths 用 net_amount 单位万元（10000），换算成亿
        amt_yi = round(float(it.get("net_amount") or 0) / 10000.0, 2)
        return {
            "name": it.get("industry"),
            "code": it.get("ts_code"),
            "pct": it.get("pct_change"),
            "main_inflow_yi" if sign > 0 else "main_outflow_yi": amt_yi,
            "leader": it.get("lead_stock"),
            "leader_pct": it.get("pct_change_stock"),
            "company_num": it.get("company_num"),
        }

    return [_norm(it, 1) for it in sorted_in[:top_n]], \
           [_norm(it, -1) for it in sorted_in[-top_n:][::-1]], "ok"


def _tushare_concept_moneyflow_ths(trade_date: str, top_n: int = 5) -> tuple[list | None, list | None, str]:
    """同花顺概念资金流。net_amount 单位**万元**。"""
    rows, status = _tushare_call("moneyflow_cnt_ths", trade_date=trade_date)
    if not rows:
        return None, None, status
    valid = [d for d in rows if isinstance(d.get("net_amount"), (int, float))]
    sorted_in = sorted(valid, key=lambda x: float(x["net_amount"]), reverse=True)

    def _norm(it: dict, sign: int) -> dict:
        amt_yi = round(float(it.get("net_amount") or 0) / 10000.0, 2)
        return {
            "name": it.get("name"),
            "code": it.get("ts_code"),
            "pct": it.get("pct_change"),
            "main_inflow_yi" if sign > 0 else "main_outflow_yi": amt_yi,
            "leader": it.get("lead_stock"),
            "leader_pct": it.get("pct_change_stock"),
            "company_num": it.get("company_num"),
        }

    return [_norm(it, 1) for it in sorted_in[:top_n]], \
           [_norm(it, -1) for it in sorted_in[-top_n:][::-1]], "ok"


def _tushare_stock_moneyflow_official(ts_code: str, start_date: str, end_date: str) -> tuple[list | None, str]:
    """Tushare 官方个股资金流（沪深京三所）。net_mf_amount 单位**万元**。
    DC 与 aspd EM 都失败时的三级后备。
    """
    rows, status = _tushare_call(
        "moneyflow", ts_code=ts_code,
        start_date=start_date, end_date=end_date,
    )
    if not rows:
        return None, status
    out = []
    for r in rows:
        # 用 elg+lg 作为"主力"近似
        elg_buy = float(r.get("buy_elg_amount") or 0)
        elg_sell = float(r.get("sell_elg_amount") or 0)
        lg_buy = float(r.get("buy_lg_amount") or 0)
        lg_sell = float(r.get("sell_lg_amount") or 0)
        main_net_wan = (elg_buy + lg_buy) - (elg_sell + lg_sell)
        out.append({
            "trade_date": r.get("trade_date"),
            "main_net_yi_today": round(main_net_wan / 10000.0, 4),
            "net_mf_yi": round(float(r.get("net_mf_amount") or 0) / 10000.0, 4),
            "_source": "tushare_moneyflow_official",
        })
    return out, "ok"


def _tushare_stock_moneyflow_dc(ts_code: str, start_date: str, end_date: str) -> tuple[list | None, str]:
    """东财个股资金流。net_amount 单位 万元。返回最近 N 个交易日 DESC。

    ts_code 必须是 6 位代码 + .SH/.SZ/.BJ 后缀。
    """
    rows, status = _tushare_call(
        "moneyflow_dc", ts_code=ts_code,
        start_date=start_date, end_date=end_date,
    )
    if not rows:
        return None, status
    # tushare 返回 DESC by trade_date
    return rows, "ok"


def _resolve_ts_code(bare: str) -> str:
    """6 位代码 → 加 .SH/.SZ/.BJ 后缀。"""
    bare = (bare or "").zfill(6)
    if bare.startswith(("60", "68", "90", "11", "13")):
        return f"{bare}.SH"
    if bare.startswith(("00", "30", "20")):
        return f"{bare}.SZ"
    if bare.startswith(("4", "8", "92")):
        return f"{bare}.BJ"
    return f"{bare}.SH"


# ---- EM push2 行业 / 概念主力净流入（best-effort, 可能 502）----
def _em_clist_moneyflow(fs_filter: str, top_n: int = 5) -> tuple[list | None, list | None, str]:
    """EM push2 clist 主力净流入查询。

    Args:
        fs_filter: 'm:90+t:2'=行业 / 'm:90+t:3'=概念
        top_n: 取 top N 主力净流入 + bottom N 主力净流出

    Returns:
        (top_inflow_list, top_outflow_list, status_str)
        status_str ∈ {'ok', '502_upstream', 'no_data', 'exception:...'}
    """
    try:
        import requests  # type: ignore
    except ImportError:
        return None, None, "requests_not_installed"

    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36",
        "Referer": "https://data.eastmoney.com/",
    }
    base_params = {
        "pn": "1", "pz": "50", "np": "1",
        "fltt": "2", "invt": "2",
        "fs": fs_filter,
        "fields": "f3,f12,f14,f62,f184,f128,f140",
        "fid": "f62",
    }

    # ascending = bottom (outflow), descending (po=1) = top (inflow)
    try:
        wait = _EM_MIN_INTERVAL_PT - (time.time() - _em_last_call_pt[0])
        if wait > 0:
            time.sleep(wait + random.uniform(0.1, 0.3))
        # top inflow (po=1: DESC)
        r1 = requests.get(
            "https://push2.eastmoney.com/api/qt/clist/get",
            params={**base_params, "po": "1"},
            headers=headers, timeout=12,
        )
        _em_last_call_pt[0] = time.time()
    except Exception as exc:  # noqa: BLE001
        return None, None, f"exception_inflow:{exc}"

    if r1.status_code == 502 or r1.status_code >= 500:
        return None, None, f"upstream_502_status_{r1.status_code}"
    try:
        d1 = r1.json()
    except Exception as exc:  # noqa: BLE001
        return None, None, f"json_parse_inflow:{exc}"
    if d1.get("rc") != 0:
        return None, None, f"rc_{d1.get('rc')}"

    items_in = (d1.get("data") or {}).get("diff") or []
    inflow_rows = []
    for it in items_in[:top_n]:
        inflow_rows.append({
            "name": it.get("f14"),
            "code": it.get("f12"),
            "pct": it.get("f3"),
            "main_inflow_yi": round((it.get("f62") or 0) / 1e8, 2),
            "main_inflow_ratio_pct": it.get("f184"),
            "leader": it.get("f128"),
            "leader_code": it.get("f140"),
        })

    # bottom = outflow (po=0)
    try:
        time.sleep(1.0 + random.uniform(0.1, 0.3))
        r2 = requests.get(
            "https://push2.eastmoney.com/api/qt/clist/get",
            params={**base_params, "po": "0"},
            headers=headers, timeout=12,
        )
        _em_last_call_pt[0] = time.time()
    except Exception as exc:  # noqa: BLE001
        return inflow_rows, None, f"exception_outflow:{exc}"

    outflow_rows = []
    if r2.status_code < 500:
        try:
            d2 = r2.json()
            items_out = (d2.get("data") or {}).get("diff") or []
            for it in items_out[:top_n]:
                outflow_rows.append({
                    "name": it.get("f14"),
                    "code": it.get("f12"),
                    "pct": it.get("f3"),
                    "main_outflow_yi": round((it.get("f62") or 0) / 1e8, 2),
                    "main_outflow_ratio_pct": it.get("f184"),
                    "leader": it.get("f128"),
                })
        except Exception:  # noqa: BLE001
            pass

    return inflow_rows, outflow_rows, "ok"


def _em_industry_moneyflow(top_n: int = 5) -> tuple[list | None, list | None, str]:
    return _em_clist_moneyflow("m:90+t:2", top_n=top_n)


def _em_concept_moneyflow(top_n: int = 5) -> tuple[list | None, list | None, str]:
    return _em_clist_moneyflow("m:90+t:3", top_n=top_n)


# ---------------------------------------------------------------------------
# DingTalk 自定义机器人推送（2026-06-10 新增）
#
# 需要在钉钉群里添加"自定义机器人"，拿到 webhook URL 和加签密钥。
# 配置（写入 /root/.agim/env，cron 会自动 source）：
#   DINGTALK_WEBHOOK_URL=https://oapi.dingtalk.com/robot/send?access_token=xxxxxxxxxxxx
#   DINGTALK_SECRET=SECxxxxxxxxxx
#
# 加签算法：timestamp + sign 加在 URL query 上。
# 文档：https://open.dingtalk.com/document/robots/customize-robot-security-settings
# ---------------------------------------------------------------------------
def push_dingtalk(
    title: str,
    body_md: str,
    *,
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

    # 加签
    url = webhook
    if secret:
        ts = str(round(_t.time() * 1000))
        string_to_sign = f"{ts}\n{secret}"
        hmac_code = hmac.new(
            secret.encode("utf-8"),
            string_to_sign.encode("utf-8"),
            digestmod=hashlib.sha256,
        ).digest()
        sign = urllib.parse.quote_plus(base64.b64encode(hmac_code))
        sep = "&" if "?" in url else "?"
        url = f"{url}{sep}timestamp={ts}&sign={sign}"

    # DingTalk markdown 单条 ≤ ~20000 字节，超长截断
    body_truncated = body_md if len(body_md.encode("utf-8")) <= 18000 else (
        body_md.encode("utf-8")[:18000].decode("utf-8", errors="ignore")
        + "\n\n... [内容过长已截断，查邮件附件] ..."
    )

    payload: dict = {
        "msgtype": "markdown",
        "markdown": {
            "title": title[:80],
            "text": body_truncated,
        },
    }
    if at_mobiles or at_all:
        payload["at"] = {"atMobiles": at_mobiles or [], "isAtAll": bool(at_all)}

    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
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


if __name__ == "__main__":
    # quick smoke test
    print("[smoke] fin-data trade-cal today:")
    try:
        cal = query_fin_data(
            "/api/v1/findata/stock/trade-cal",
            {"start_date": yyyymmdd(), "end_date": yyyymmdd()},
        )
        print(json.dumps(cal, ensure_ascii=False, indent=2))
    except Exception as exc:  # noqa: BLE001
        print(f"  failed: {exc}")

    print("\n[smoke] ths_hot_stocks_today():")
    res = ths_hot_stocks_today()
    print(f"  date={res.get('date')} count={res.get('count')} err={res.get('error')}")
    if res.get("stocks"):
        print(f"  first 3:")
        for s in res["stocks"][:3]:
            print(f"    {s}")

    print("\n[smoke] em_slist_sectors('000426'):")
    res = em_slist_sectors("000426")
    print(f"  total={res.get('total')} err={res.get('error')}")
    print(f"  concept_tags={res.get('concept_tags', [])[:8]}")

    print("\n[smoke] em_holder_number('600988'):")
    res = em_holder_number("600988", periods=4)
    print(f"  err={res.get('error')} periods={len(res.get('history', []))}")
    for h in res.get("history", [])[:4]:
        print(f"    {h}")

    print("\n[smoke] capital_flow_north_south(days=5):")
    cf = capital_flow_north_south(days=5)
    n = cf.get("north", {}).get("today", {})
    s = cf.get("south", {}).get("today", {})
    print(f"  north today: total={n.get('top10_total_amount_yi')}亿 sh={n.get('sh_top10_yi')} sz={n.get('sz_top10_yi')}")
    print(f"  south today: buy={s.get('buy_yi')}亿 sell={s.get('sell_yi')}亿 net={s.get('net_yi')}亿")
    print(f"  south cum_net_5d: {cf.get('south', {}).get('cumulative_net_yi')}亿")
    print(f"  south_top10: {len(cf.get('south', {}).get('top10_today', []))} 只")

    print("\n[smoke] capital_flow_sector_today():")
    sect = capital_flow_sector_today()
    print(f"  EM status: {sect.get('_em_status')}")
    print(f"  top5_up_pct: {[s.get('name') for s in (sect.get('top5_up_pct') or [])[:3]]}")
    print(f"  main_inflow: {[s.get('name') for s in (sect.get('top5_main_inflow') or [])[:3]] if sect.get('top5_main_inflow') else 'unavailable'}")

    print("\n[smoke] capital_flow_concept_today():")
    cpt = capital_flow_concept_today()
    print(f"  topics count: {len(cpt.get('topics', []))}")
    for t in (cpt.get('topics') or [])[:3]:
        print(f"    - {t.get('plate_name')} (level {t.get('level')}, {t.get('constituents')} 只)")

    print("\n[smoke] capital_flow_for_holdings:")
    cfh = capital_flow_for_holdings(["000426"])
    for it in cfh.get("items", []):
        print(f"    {it}")
    print(f"  alerts: {cfh.get('alerts')}")

    print("\n[smoke] capital_flow_weekly_sector_consistency(15):")
    wk = capital_flow_weekly_sector_consistency(days=15)
    print(f"  trend_up: {[(r.get('name'), r.get('cumulative_pct')) for r in (wk.get('trend_up_industries') or [])[:3]]}")
    print(f"  trend_down: {[(r.get('name'), r.get('cumulative_pct')) for r in (wk.get('trend_down_industries') or [])[:3]]}")
    print(f"  north_top_freq: {[(r.get('name'), r.get('days_in_top10')) for r in (wk.get('north_top_stocks_frequency') or [])[:3]]}")
