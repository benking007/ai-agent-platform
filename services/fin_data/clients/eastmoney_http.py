"""Shared Eastmoney HTTP JSON fetch.

``urllib`` tells the server ``Accept-Encoding: identity`` and does not
decompress the body. Eastmoney's CDN still gzip-compresses some F10
responses (seen on bank ZYZB for 600926 / 601077 / 601658 / 601860 /
601939). Parsing those bytes as UTF-8 JSON fails. Every Eastmoney caller
that uses this helper gets gzip, deflate, and (when a brotli package is
installed) br handling in one place.
"""

from __future__ import annotations

import gzip
import importlib
import json
import os
import urllib.request
import zlib
from typing import Any

DEFAULT_USER_AGENT = "ai-agent-platform fin-data"


def decode_http_body(raw: bytes, content_encoding: str | None = None) -> bytes:
    """Return the uncompressed body.

    Codings are undone in reverse application order. A gzip magic prefix is
    still inflated when the header is missing or claims ``identity`` — that
    is the failure mode when a CDN compresses despite ``Accept-Encoding``.
    """
    data = bytes(raw or b"")
    encodings = [
        part.strip().lower()
        for part in str(content_encoding or "").split(",")
        if part.strip()
    ]
    if not encodings and data[:2] == b"\x1f\x8b":
        encodings = ["gzip"]
    for encoding in reversed(encodings):
        data = _decode_one(data, encoding)
    if data[:2] == b"\x1f\x8b":
        data = _gunzip(data)
    return data


def _decode_one(data: bytes, encoding: str) -> bytes:
    if encoding in {"", "identity", "none"}:
        return data
    if encoding in {"gzip", "x-gzip"}:
        return _gunzip(data)
    if encoding in {"deflate", "x-deflate"}:
        return _inflate(data)
    if encoding in {"br", "brotli"}:
        return _decompress_brotli(data)
    if data[:2] == b"\x1f\x8b":
        return _gunzip(data)
    raise OSError(f"unsupported Content-Encoding: {encoding}")


def _gunzip(data: bytes) -> bytes:
    if data[:1] in (b"{", b"["):
        return data
    try:
        return gzip.decompress(data)
    except (OSError, EOFError, zlib.error):
        if data[:1] in (b"{", b"["):
            return data
        raise


def _inflate(data: bytes) -> bytes:
    try:
        return zlib.decompress(data)
    except zlib.error:
        return zlib.decompress(data, -zlib.MAX_WBITS)


def _decompress_brotli(data: bytes) -> bytes:
    for name in ("brotli", "brotlicffi"):
        try:
            module = importlib.import_module(name)
        except ImportError:
            continue
        decompress = getattr(module, "decompress", None)
        if callable(decompress):
            return decompress(data)
    raise OSError(
        "Eastmoney Content-Encoding is br, but neither the brotli nor "
        "brotlicffi package is installed"
    )


def content_encoding(response: Any) -> str | None:
    headers = getattr(response, "headers", None)
    if headers is not None:
        getter = getattr(headers, "get", None)
        if callable(getter):
            value = getter("Content-Encoding")
            if value:
                return str(value)
    info = getattr(response, "info", None)
    if callable(info):
        try:
            value = info().get("Content-Encoding")
        except (AttributeError, TypeError, ValueError):
            value = None
        if value:
            return str(value)
    return None


def get_json(
    url: str,
    *,
    opener=None,
    timeout: float = 12,
    headers: dict[str, str] | None = None,
    referer: str | None = None,
    user_agent: str | None = None,
) -> Any:
    """GET ``url`` and parse JSON, decompressing the body first.

    ``opener`` matches ``urllib.request.urlopen(request, timeout=)`` so tests
    can substitute a fake. ``Accept-Encoding`` is set explicitly: once that
    header is present, ``http.client`` will not overwrite it with ``identity``.
    """
    hdrs = {
        "User-Agent": user_agent or os.getenv("EASTMONEY_USER_AGENT", DEFAULT_USER_AGENT),
        "Accept": "application/json, text/plain, */*",
        "Accept-Encoding": "gzip, deflate",
    }
    if referer:
        hdrs["Referer"] = referer
    if headers:
        hdrs.update(headers)
    request = urllib.request.Request(url, headers=hdrs)
    open_fn = opener or urllib.request.urlopen
    with open_fn(request, timeout=timeout) as response:
        raw = response.read()
        encoding = content_encoding(response)
    text = decode_http_body(raw, encoding).decode("utf-8")
    return json.loads(text)
