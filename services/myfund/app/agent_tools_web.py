# -*- coding: utf-8 -*-
"""Agent 网页搜索与公开网页抓取实现。

兼容入口仍由 :mod:`app.agent_tools` 导出；搜索节流状态也只保留在那里，
以确保历史 patch 路径与进程级单锁语义不变。
"""
from __future__ import annotations

import asyncio
import codecs
import html
import ipaddress
import json
import re
import socket
import sys
import time
from typing import Any
from urllib.parse import parse_qs, quote_plus, unquote, urljoin, urlparse

import httpx

from . import config
from .facade_compat import resolve_facade_dependency
from .text_quality import text_quality_issue

WEB_SEARCH_MAX_CHARS = 4000
WEB_SEARCH_SNIPPET_MAX = 220
WEB_FETCH_MAX_CHARS = 6000
# 响应体按字节流式读取并在此处截断：15s 读超时只约束两次收包间隔，
# 一个快速流式返回的超大 URL 否则会先把内存吃满。
WEB_FETCH_MAX_BYTES = 2 * 1024 * 1024
_WEB_FETCH_TEXT_TYPES = (
    "text/",
    "application/xhtml",
    "application/xml",
    "application/json",
    "application/ld+json",
    "application/rss",
    "application/atom",
    "application/javascript",
)
WEB_SEARCH_MIN_INTERVAL = 0.8
WEB_SEARCH_TIME_RANGES = ("none", "day", "week", "month", "year")
WEB_SEARCH_CATEGORIES = ("general", "news", "it", "science")
_WEB_UA = (
    "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
_AGENT_TOOLS_FACADE_ORIGINALS: dict[str, Any] = {}


def _agent_tools_compat_attr(name: str, default: Any) -> Any:
    """Honor legacy patches made through ``app.agent_tools``."""

    original = _AGENT_TOOLS_FACADE_ORIGINALS.get(name)
    if original is not None:
        return resolve_facade_dependency(
            f"{__package__}.agent_tools",
            name,
            default,
            original,
        )
    facade = sys.modules.get(f"{__package__}.agent_tools")
    if facade is None:
        return default
    return getattr(facade, name, default)


def _agent_tools_facade() -> Any:
    facade = sys.modules.get(f"{__package__}.agent_tools")
    if facade is None:
        from . import agent_tools as facade

    return facade


def _str_arg(args: dict, key: str, default: str = "") -> str:
    val = args.get(key, default)
    if val is None:
        return default
    return str(val).strip()


def _err_text(msg: str) -> str:
    return msg


_NAT64_PREFIX = ipaddress.IPv6Network("64:ff9b::/96")


def _ip_blocked(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    # IPv4-mapped / NAT64 地址按内嵌的 IPv4 判定，否则 ::ffff:100.64.0.1 会被当成公网。
    mapped = getattr(ip, "ipv4_mapped", None)
    if mapped is not None:
        return _ip_blocked(mapped)
    if isinstance(ip, ipaddress.IPv6Address) and ip in _NAT64_PREFIX:
        return _ip_blocked(ipaddress.IPv4Address(ip.packed[-4:]))
    # not is_global 一条覆盖 private/loopback/link-local/reserved 以及
    # 100.64.0.0/10（RFC 6598，阿里云元数据 100.100.100.200 在此段）。
    return bool(
        not ip.is_global
        or ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def public_host_error(host: str, port: int | None = None) -> str | None:
    """主机名/IP 只允许解析到公网地址；通过返回 None。供通知 webhook/SMTP 复用。"""

    name = (host or "").strip().strip("[]")
    if not name:
        return "缺少主机"
    low = name.lower()
    if low in {"localhost", "localhost.localdomain"} or low.endswith(".localhost"):
        return "禁止访问内网地址"
    ip_blocked = _agent_tools_compat_attr("_ip_blocked", _ip_blocked)
    try:
        ip = ipaddress.ip_address(name)
    except ValueError:
        ip = None
    if ip is not None:
        return "禁止访问内网地址" if ip_blocked(ip) else None
    try:
        infos = socket.getaddrinfo(name, port or None)
    except OSError:
        return "无法解析主机"
    for info in infos:
        try:
            if ip_blocked(ipaddress.ip_address(info[4][0])):
                return "禁止访问内网地址"
        except ValueError:
            continue
    return None


def public_http_url_error(url: str) -> str | None:
    """http/https 白名单 + 禁内网 IP；通过返回 None。"""

    raw = (url or "").strip()
    if not raw:
        return "缺少 url"
    parsed = urlparse(raw)
    if parsed.scheme not in {"http", "https"}:
        return "参数错误: url 仅支持 http/https"
    host = (parsed.hostname or "").strip()
    if not host:
        return "参数错误: url 无主机"
    low = host.lower()
    if low in {"localhost", "localhost.localdomain"} or low.endswith(".localhost"):
        return "参数错误: 禁止访问内网地址"
    ip_blocked = _agent_tools_compat_attr("_ip_blocked", _ip_blocked)
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        ip = None
    if ip is not None:
        return "参数错误: 禁止访问内网地址" if ip_blocked(ip) else None
    try:
        infos = socket.getaddrinfo(host, parsed.port or None)
    except OSError:
        return "抓取失败: 无法解析主机"
    for info in infos:
        addr = info[4][0]
        try:
            if ip_blocked(ipaddress.ip_address(addr)):
                return "参数错误: 禁止访问内网地址"
        except ValueError:
            continue
    return None


def _strip_html(raw: str) -> str:
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", raw or "")
    text = re.sub(r"(?is)<[^>]+>", " ", text)
    text = html.unescape(text)
    return re.sub(r"\s+", " ", text).strip()


def _decode_web_body(body: bytes, content_type: str, *, truncated: bool = False) -> str:
    """Decode bounded bytes without httpx's implicit UTF-8/replacement fallback.

    Old Chinese finance pages often declare GB2312 only in HTML. A byte-cap
    may cut one multibyte character; an incremental decoder ignores only that
    incomplete tail, never malformed bytes elsewhere in the response.
    """
    candidates: list[str] = []
    for mark, encoding in ((codecs.BOM_UTF32_LE, "utf-32"),
                           (codecs.BOM_UTF32_BE, "utf-32"),
                           (codecs.BOM_UTF8, "utf-8-sig"),
                           (codecs.BOM_UTF16_LE, "utf-16"),
                           (codecs.BOM_UTF16_BE, "utf-16")):
        if body.startswith(mark):
            candidates.append(encoding)
            break
    charset = re.search(r"charset\s*=\s*[\"']?\s*([\w.-]+)", content_type, re.I)
    if charset:
        candidates.append(charset.group(1))
    # ASCII-compatible declarations can be read before the body is decoded.
    head = body[:65536].decode("latin-1")
    for tag in re.findall(r"<meta\b[^>]*>|<\?xml\b[^>]*\?>", head, re.I):
        declaration = re.search(r"(?:charset|encoding)\s*=\s*[\"']?\s*([\w.-]+)", tag, re.I)
        if declaration:
            candidates.append(declaration.group(1))
    candidates.extend(("utf-8", "gb18030"))
    seen: set[str] = set()
    for encoding in candidates:
        try:
            codec = codecs.lookup(encoding).name
            if codec in {"gb2312", "gbk"}:
                codec = "gb18030"
            if codec in seen:
                continue
            seen.add(codec)
            raw = codecs.getincrementaldecoder(codec)(errors="strict").decode(body, final=not truncated)
        except (LookupError, UnicodeError, TypeError):
            continue
        if text_quality_issue(_strip_html(raw)):
            # A successful strict decode containing replacements was already
            # damaged upstream; another codec must not disguise that loss.
            raise ValueError("页面编码损坏，未作为可用资料")
        return raw
    raise ValueError("无法可靠解码页面，未作为可用资料")


def _decode_ddg_href(href: str) -> str:
    href = html.unescape(href or "").strip()
    if href.startswith("//"):
        href = "https:" + href
    parsed = urlparse(href)
    qs = parse_qs(parsed.query)
    if qs.get("uddg"):
        return unquote(qs["uddg"][0])
    return href


_ATTR_CLASS_RE = re.compile(r"""\bclass\s*=\s*(['"])(.*?)\1""", re.IGNORECASE)
_ATTR_HREF_RE = re.compile(r"""\bhref\s*=\s*(['"])(.*?)\1""", re.IGNORECASE)
_A_TAG_RE = re.compile(r"<a\b([^>]*)>(.*?)</a>", re.IGNORECASE | re.DOTALL)
_SNIPPET_RE = re.compile(
    r"""class\s*=\s*(['"])[^'"]*\bresult-snippet\b[^'"]*\1[^>]*>(.*?)</(?:td|span|div|p)>""",
    re.IGNORECASE | re.DOTALL,
)


def parse_ddg_lite_results(
    html_text: str, *, limit: int = 5
) -> list[dict[str, str]]:
    items: list[dict[str, str]] = []
    a_tag_re = _agent_tools_compat_attr("_A_TAG_RE", _A_TAG_RE)
    attr_class_re = _agent_tools_compat_attr("_ATTR_CLASS_RE", _ATTR_CLASS_RE)
    attr_href_re = _agent_tools_compat_attr("_ATTR_HREF_RE", _ATTR_HREF_RE)
    strip_html = _agent_tools_compat_attr("_strip_html", _strip_html)
    decode_href = _agent_tools_compat_attr("_decode_ddg_href", _decode_ddg_href)
    for match in a_tag_re.finditer(html_text or ""):
        attrs, inner = match.group(1), match.group(2)
        class_match = attr_class_re.search(attrs)
        if not class_match or "result-link" not in class_match.group(2):
            continue
        href_match = attr_href_re.search(attrs)
        href = href_match.group(2) if href_match else ""
        title = strip_html(inner)
        url = decode_href(href)
        if title or url:
            items.append({"title": title, "url": url, "snippet": ""})
    snippet_re = _agent_tools_compat_attr("_SNIPPET_RE", _SNIPPET_RE)
    snippets = snippet_re.findall(html_text or "")
    for index, pair in enumerate(snippets):
        snippet = pair[1] if isinstance(pair, tuple) else pair
        if index < len(items):
            items[index]["snippet"] = strip_html(snippet)
    return items[:limit]


async def _throttle_web_search() -> None:
    # The façade owns the one process-level lock and timestamp.  Keeping the
    # write there also preserves direct legacy assignments to
    # ``app.agent_tools._WEB_SEARCH_LAST``.
    facade = _agent_tools_facade()
    with facade._WEB_SEARCH_STATE_LOCK:
        now = time.monotonic()
        scheduled = max(
            now,
            facade._WEB_SEARCH_LAST + facade.WEB_SEARCH_MIN_INTERVAL,
        )
        facade._WEB_SEARCH_LAST = scheduled
    wait = scheduled - now
    if wait > 0:
        await asyncio.sleep(wait)


def _clip_search_text(text: str, limit: int) -> str:
    raw = (text or "").strip()
    if len(raw) <= limit:
        return raw
    return raw[: limit - 1] + "…"


def _format_search_hits(
    items: list[dict[str, str]],
    *,
    source: str = "",
    engines: list[str] | None = None,
) -> str:
    lines: list[str] = []
    if source:
        lines.append(source)
    if engines:
        lines.append("来源引擎: " + ", ".join(engines))
    clip_text = _agent_tools_compat_attr("_clip_search_text", _clip_search_text)
    snippet_max = _agent_tools_compat_attr(
        "WEB_SEARCH_SNIPPET_MAX", WEB_SEARCH_SNIPPET_MAX
    )
    for index, item in enumerate(items, 1):
        title = (item.get("title") or "").strip() or "(无标题)"
        url = (item.get("url") or "").strip()
        snippet = clip_text(
            item.get("snippet") or item.get("content") or "",
            snippet_max,
        )
        lines.append(f"{index}. {title}\n   {url}\n   {snippet}")
    text = "\n".join(lines)
    max_chars = _agent_tools_compat_attr(
        "WEB_SEARCH_MAX_CHARS", WEB_SEARCH_MAX_CHARS
    )
    if len(text) <= max_chars:
        return text
    note = "…(已截断)"
    return text[: max_chars - len(note)] + note


def parse_searxng_results(
    payload: Any, *, limit: int = 8
) -> tuple[list[dict[str, str]], list[str]]:
    if not isinstance(payload, dict):
        return [], []
    raw = payload.get("results")
    if not isinstance(raw, list):
        return [], []
    items: list[dict[str, str]] = []
    engines: list[str] = []
    seen: set[str] = set()
    for row in raw:
        if not isinstance(row, dict):
            continue
        title = str(row.get("title") or "").strip()
        url = str(row.get("url") or "").strip()
        content = str(row.get("content") or row.get("snippet") or "").strip()
        if not title and not url:
            continue
        items.append({"title": title, "url": url, "snippet": content})
        candidates: list[str] = []
        engine = row.get("engine")
        if isinstance(engine, str) and engine.strip():
            candidates.append(engine.strip())
        extra = row.get("engines")
        if isinstance(extra, list):
            candidates.extend(
                str(item).strip() for item in extra if str(item).strip()
            )
        for name in candidates:
            if name not in seen:
                seen.add(name)
                engines.append(name)
        if len(items) >= limit:
            break
    return items, engines


def _load_response_json(resp: Any) -> Any:
    try:
        data = resp.json()
        if callable(data):
            data = data()
        return data
    except Exception:
        pass
    try:
        return json.loads(getattr(resp, "text", None) or "")
    except Exception:
        return None


async def _searxng_search(
    query: str,
    *,
    time_range: str = "none",
    category: str = "general",
    language: str = "",
) -> tuple[list[dict[str, str]], list[str]]:
    runtime_config = _agent_tools_compat_attr("config", config)
    base = (
        getattr(runtime_config, "SEARXNG_URL", "") or "http://127.0.0.1:18080"
    ).rstrip("/")
    params: dict[str, str] = {
        "q": query,
        "format": "json",
        "categories": category or "general",
    }
    if time_range and time_range != "none":
        params["time_range"] = time_range
    if language:
        params["language"] = language
    http_client = _agent_tools_compat_attr("httpx", httpx)
    try:
        async with http_client.AsyncClient(
            timeout=None,
            follow_redirects=True,
            headers={
                "User-Agent": _agent_tools_compat_attr("_WEB_UA", _WEB_UA),
                "Accept": "application/json",
            },
        ) as client:
            from .mybot_turn_budget import record_external_io
            record_external_io(source="web_search")
            resp = await client.get(f"{base}/search", params=params)
        if resp.status_code >= 400:
            return [], []
        load_json = _agent_tools_compat_attr("_load_response_json", _load_response_json)
        payload = load_json(resp)
        parse_results = _agent_tools_compat_attr(
            "parse_searxng_results", parse_searxng_results
        )
        items, engines = parse_results(payload)
        return items, engines
    except Exception:
        return [], []


async def _h_web_search_ddg_fallback(query: str) -> str:
    url = f"https://lite.duckduckgo.com/lite/?q={quote_plus(query)}"
    http_client = _agent_tools_compat_attr("httpx", httpx)
    error_text = _agent_tools_compat_attr("_err", _err_text)
    try:
        async with http_client.AsyncClient(
            timeout=None,
            follow_redirects=True,
            headers={
                "User-Agent": _agent_tools_compat_attr("_WEB_UA", _WEB_UA),
                "Accept": "text/html",
            },
        ) as client:
            from .mybot_turn_budget import record_external_io
            record_external_io(source="web_search_fallback")
            resp = await client.get(url)
        if resp.status_code >= 400:
            return error_text(f"搜索失败: HTTP {resp.status_code}")
        parse_results = _agent_tools_compat_attr(
            "parse_ddg_lite_results", parse_ddg_lite_results
        )
        items = parse_results(resp.text or "", limit=5)
        if not items:
            return error_text("未找到搜索结果")
        format_hits = _agent_tools_compat_attr(
            "_format_search_hits", _format_search_hits
        )
        return format_hits(items, source="来源: DuckDuckGo lite（兜底）")
    except Exception as exc:  # noqa: BLE001
        return error_text(f"搜索失败: {exc}")


async def _h_web_search(args: dict) -> str:
    str_arg = _agent_tools_compat_attr("_str", _str_arg)
    error_text = _agent_tools_compat_attr("_err", _err_text)
    query = str_arg(args, "query")
    if not query:
        return error_text("缺少 query")
    if len(query) > 200:
        query = query[:200]
    time_range = str_arg(args, "time_range", "none").lower() or "none"
    allowed_time_ranges = _agent_tools_compat_attr(
        "WEB_SEARCH_TIME_RANGES", WEB_SEARCH_TIME_RANGES
    )
    if time_range not in allowed_time_ranges:
        time_range = "none"
    category = str_arg(args, "category", "general").lower() or "general"
    allowed_categories = _agent_tools_compat_attr(
        "WEB_SEARCH_CATEGORIES", WEB_SEARCH_CATEGORIES
    )
    if category not in allowed_categories:
        category = "general"
    language = str_arg(args, "language")
    throttle = _agent_tools_compat_attr(
        "_throttle_web_search", _throttle_web_search
    )
    await throttle()
    search = _agent_tools_compat_attr("_searxng_search", _searxng_search)
    items, engines = await search(
        query,
        time_range=time_range,
        category=category,
        language=language,
    )
    if items:
        format_hits = _agent_tools_compat_attr(
            "_format_search_hits", _format_search_hits
        )
        return format_hits(
            items,
            source="来源: SearXNG",
            engines=engines[:5],
        )
    fallback = _agent_tools_compat_attr(
        "_h_web_search_ddg_fallback", _h_web_search_ddg_fallback
    )
    return await fallback(query)


async def _h_web_fetch(args: dict) -> str:
    str_arg = _agent_tools_compat_attr("_str", _str_arg)
    error_text = _agent_tools_compat_attr("_err", _err_text)
    url = str_arg(args, "url")
    validate_url = _agent_tools_compat_attr(
        "public_http_url_error", public_http_url_error
    )
    blocked = await asyncio.to_thread(validate_url, url)
    if blocked:
        return error_text(blocked)
    headers = {
        "User-Agent": _agent_tools_compat_attr("_WEB_UA", _WEB_UA),
        "Accept": "text/html,text/plain,*/*;q=0.8",
    }
    current = url
    http_client = _agent_tools_compat_attr("httpx", httpx)
    max_bytes = int(
        _agent_tools_compat_attr("WEB_FETCH_MAX_BYTES", WEB_FETCH_MAX_BYTES)
    )
    try:
        async with http_client.AsyncClient(
            timeout=http_client.Timeout(15.0, connect=5.0),
            follow_redirects=False,
            headers=headers,
        ) as client:
            for _ in range(5):
                hop_err = await asyncio.to_thread(validate_url, current)
                if hop_err:
                    return error_text(hop_err)
                from .mybot_turn_budget import record_external_io
                record_external_io(source="web_fetch")
                async with client.stream("GET", current) as resp:
                    if resp.status_code in {301, 302, 303, 307, 308}:
                        loc = (resp.headers.get("location") or "").strip()
                        if not loc:
                            return error_text("抓取失败: 重定向无 Location")
                        current = urljoin(current, loc)
                        continue
                    if resp.status_code >= 400:
                        return error_text(f"抓取失败: HTTP {resp.status_code}")
                    type_err = _web_fetch_content_type_error(
                        resp.headers.get("content-type") or ""
                    )
                    if type_err:
                        return error_text(type_err)
                    body, truncated = await _read_capped_body(resp, max_bytes)
                    raw = _decode_web_body(body, resp.headers.get("content-type") or "", truncated=truncated)
                strip_html = _agent_tools_compat_attr("_strip_html", _strip_html)
                text = strip_html(raw)
                if text_quality_issue(text):
                    return error_text("抓取失败: 页面编码损坏，未作为可用资料")
                if not text:
                    return error_text("抓取失败: 空页面")
                max_chars = _agent_tools_compat_attr(
                    "WEB_FETCH_MAX_CHARS", WEB_FETCH_MAX_CHARS
                )
                if len(text) <= max_chars and not truncated:
                    return text
                if truncated:
                    note = f"…(已截断，响应体超过 {max_bytes // 1024} KiB)"
                else:
                    note = f"…(已截断，原长{len(text)})"
                return text[: max_chars - len(note)] + note
        return error_text("抓取失败: 重定向过多")
    except Exception as exc:  # noqa: BLE001
        return error_text(f"抓取失败: {exc}")


def _web_fetch_content_type_error(content_type: str) -> str | None:
    """非文本类型（图片/压缩包/视频…）不下载：strip_html 后只剩乱码，白耗带宽。"""
    media = (content_type or "").split(";", 1)[0].strip().lower()
    if not media:
        return None
    if media.startswith(_WEB_FETCH_TEXT_TYPES) or media.endswith(("+xml", "+json")):
        return None
    return f"抓取失败: 非文本内容 ({media})"


async def _read_capped_body(resp: Any, max_bytes: int) -> tuple[bytes, bool]:
    """流式读取响应体，最多 ``max_bytes`` 字节；返回 (bytes, 是否被截断)。

    超限即停止读取并关闭连接，不等对端把整个响应体发完。
    """
    chunks: list[bytes] = []
    total = 0
    async for chunk in resp.aiter_bytes():
        if not chunk:
            continue
        if total + len(chunk) > max_bytes:
            chunks.append(chunk[: max_bytes - total])
            return b"".join(chunks), True
        chunks.append(chunk)
        total += len(chunk)
    return b"".join(chunks), False


_AGENT_TOOLS_FACADE_ORIGINALS.update(
    {
        "config": config,
        "httpx": httpx,
        "WEB_FETCH_MAX_BYTES": WEB_FETCH_MAX_BYTES,
        "WEB_FETCH_MAX_CHARS": WEB_FETCH_MAX_CHARS,
        "WEB_SEARCH_CATEGORIES": WEB_SEARCH_CATEGORIES,
        "WEB_SEARCH_MAX_CHARS": WEB_SEARCH_MAX_CHARS,
        "WEB_SEARCH_MIN_INTERVAL": WEB_SEARCH_MIN_INTERVAL,
        "WEB_SEARCH_SNIPPET_MAX": WEB_SEARCH_SNIPPET_MAX,
        "WEB_SEARCH_TIME_RANGES": WEB_SEARCH_TIME_RANGES,
        "_ATTR_CLASS_RE": _ATTR_CLASS_RE,
        "_ATTR_HREF_RE": _ATTR_HREF_RE,
        "_A_TAG_RE": _A_TAG_RE,
        "_SNIPPET_RE": _SNIPPET_RE,
        "_WEB_UA": _WEB_UA,
        "_clip_search_text": _clip_search_text,
        "_decode_ddg_href": _decode_ddg_href,
        "_format_search_hits": _format_search_hits,
        "_h_web_search_ddg_fallback": _h_web_search_ddg_fallback,
        "_ip_blocked": _ip_blocked,
        "_load_response_json": _load_response_json,
        "_searxng_search": _searxng_search,
        "_strip_html": _strip_html,
        "_throttle_web_search": _throttle_web_search,
        "parse_ddg_lite_results": parse_ddg_lite_results,
        "parse_searxng_results": parse_searxng_results,
        "public_http_url_error": public_http_url_error,
    }
)
