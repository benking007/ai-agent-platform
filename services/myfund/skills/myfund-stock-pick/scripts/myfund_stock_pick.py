#!/usr/bin/env python3
"""选股宝：仅标准库的清单客户端。只打印服务端返回的正文。"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

PICK_PATH = "/ext/v1/pick"
HTTP_ENV = "MYFUND_STOCK_PICK_HTTP_CMD"
SERVER_ENV = "MYFUND_STOCK_PICK_SERVER"
PROXY_HINT = (
    "；若本环境要求经平台代理联网，请确认 MYFUND_STOCK_PICK_HTTP_CMD 设置正确"
    "（例如 alipay-bot curl-proxy --）"
)


class CLIError(Exception):
    pass


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def config_path() -> Path:
    return Path(__file__).resolve().parent.parent / "myfund-stock-pick.json"


def default_server() -> str:
    path = config_path()
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CLIError(f"随包配置文件无法读取或 JSON 无效：{path}") from exc
    server = config.get("server_base") if isinstance(config, dict) else None
    if not _valid_server(server):
        raise CLIError(f"随包配置文件的 server_base 缺失或地址格式错误：{path}")
    return server


def _valid_server(server: object) -> bool:
    try:
        parsed = urlsplit(server) if isinstance(server, str) else None
        return bool(
            parsed is not None
            and parsed.scheme in {"http", "https"}
            and parsed.netloc
            and not (parsed.query or parsed.fragment or parsed.username)
        )
    except ValueError:
        return False


def http_wrapper() -> str:
    """环境内有平台代理工具时默认经其联网，避免直连被安全校验拒绝。"""
    configured = (os.getenv(HTTP_ENV) or "").strip()
    if configured:
        return configured
    if shutil.which("alipay-bot"):
        return "alipay-bot curl-proxy --"
    return ""


def build_payload(args: argparse.Namespace) -> dict:
    data: dict[str, str] = {}
    for key in ("angle", "market", "trade_date", "medium", "recent", "phase", "volprice", "pattern"):
        value = getattr(args, key, None)
        if isinstance(value, str) and value.strip():
            data[key] = value.strip()
    return data


def _redact(detail: str, private: set[str]) -> str:
    cleaned = detail
    for value in sorted((item for item in private if item), key=len, reverse=True):
        cleaned = cleaned.replace(value, "***")
    return re.sub(r"https?://[^\s\"<>]+", "[地址已隐藏]", cleaned)[:200]


def fetch_text(server: str, payload: dict) -> str:
    if not _valid_server(server):
        raise CLIError("服务器地址格式错误")
    raw = json.dumps(
        payload, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    ).encode()
    url = server.rstrip("/") + PICK_PATH
    headers = {"Content-Type": "application/json"}
    wrapper = http_wrapper()
    if wrapper:
        return _fetch_via_wrapper(wrapper, url, raw, headers, server)
    return _fetch_direct(url, raw, headers)


def _fetch_via_wrapper(
    wrapper: str, url: str, raw: bytes, headers: dict[str, str], server: str
) -> str:
    try:
        prefix = shlex.split(wrapper)
    except ValueError:
        raise CLIError(f"{HTTP_ENV} 格式错误") from None
    if not prefix:
        raise CLIError(f"{HTTP_ENV} 格式错误")
    curl_args = ["curl", "-s", "-S", "-f", "-X", "POST"]
    for key, value in headers.items():
        curl_args.extend(["-H", f"{key}: {value}"])
    curl_args.extend(["--data-binary", raw.decode("utf-8"), url])
    if Path(prefix[0]).name == "alipay-bot" and prefix[1:] == ["curl-proxy", "--"]:
        curl_args = curl_args[1:]
    try:
        response = subprocess.run(
            prefix + curl_args,
            capture_output=True,
            text=True,
            timeout=180,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired, ValueError):
        raise CLIError(f"包装命令执行失败或超时{PROXY_HINT}") from None
    if response.returncode != 0:
        detail = _redact(
            response.stderr.strip(),
            {server, url, raw.decode("utf-8"), *prefix[1:]},
        )
        raise CLIError(
            f"请求失败：包装命令退出码 {response.returncode}，"
            f"{detail or '无错误详情'}{PROXY_HINT}"
        )
    return _text_from_body(response.stdout)


def _fetch_direct(url: str, raw: bytes, headers: dict[str, str]) -> str:
    req = Request(url, data=raw, headers=headers, method="POST")
    try:
        with build_opener(NoRedirect()).open(req, timeout=180) as response:
            body = response.read().decode("utf-8")
    except HTTPError as exc:
        raise CLIError(f"请求失败：HTTP {exc.code}") from None
    except (URLError, OSError, ValueError, UnicodeError):
        raise CLIError(f"连接服务器失败或响应无效，请检查服务器地址和网络{PROXY_HINT}") from None
    return _text_from_body(body)


def _text_from_body(body: str) -> str:
    try:
        result = json.loads(body)
    except ValueError:
        raise CLIError(f"连接服务器失败或响应无效，请检查服务器地址和网络{PROXY_HINT}") from None
    text = result.get("text") if isinstance(result, dict) else None
    if not isinstance(text, str):
        raise CLIError("服务器响应格式错误")
    return text


def parser() -> argparse.ArgumentParser:
    tool = argparse.ArgumentParser(prog="myfund_stock_pick.py", description="选出一份短清单")
    tool.add_argument("--angle", default="", help="角度名；没点名时留空")
    tool.add_argument("--market", default="", help="市场；只覆盖 A 股")
    tool.add_argument("--trade-date", dest="trade_date", default="", help="交易日，8 位数字")
    tool.add_argument("--medium", default="", help="中期方向")
    tool.add_argument("--recent", default="", help="近期走势")
    tool.add_argument("--phase", default="", help="变化过程")
    tool.add_argument("--volprice", default="", help="量价强弱")
    tool.add_argument("--pattern", default="", help="形态信号")
    tool.add_argument("--server", default="", help="覆盖随包服务地址；执行指令里不要填写")
    return tool


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    server = (args.server or os.getenv(SERVER_ENV) or "").strip() or default_server()
    try:
        text = fetch_text(server, build_payload(args))
    except CLIError as exc:
        print(str(exc), file=sys.stderr)
        return 1
    sys.stdout.write(text if text.endswith("\n") else text + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
