#!/usr/bin/env python3
"""盯盘宝：仅标准库的安装注册、盯盘管理与事件查询客户端。"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import math
import os
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener


class CLIError(Exception):
    pass


def default_server() -> str:
    path = Path(__file__).resolve().parent.parent / "myfund-watch.json"
    try:
        config = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise CLIError(f"随包配置文件无法读取或 JSON 无效：{path}") from exc
    server = config.get("server_base") if isinstance(config, dict) else None
    try:
        parsed = urlsplit(server) if isinstance(server, str) else None
        valid = (
            parsed is not None
            and parsed.scheme in {"http", "https"}
            and parsed.netloc
            and not (parsed.query or parsed.fragment or parsed.username)
        )
    except ValueError:
        valid = False
    if not valid:
        raise CLIError(f"随包配置文件的 server_base 缺失或地址格式错误：{path}")
    return server


def stamp() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def directory() -> Path:
    path = Path.home() / ".myfund-watch"
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)
    return path


def load(name: str, default=None):
    path = directory() / name
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise CLIError(
            "本地文件无法读取，请检查 ~/.myfund-watch 下的 JSON 文件"
        ) from None


def save(name: str, value: dict) -> None:
    root = directory()
    fd, temporary = tempfile.mkstemp(prefix=".watch-", dir=root)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, root / name)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def redact(value):
    if isinstance(value, dict):
        if value.get("type") == "qq":
            return {"type": "qq"}
        return {
            k: (
                "***"
                if k.lower()
                in {"secret", "secret_hash", "webhook", "sign", "access_token"}
                else redact(v)
            )
            for k, v in value.items()
        }
    if isinstance(value, list):
        return [redact(v) for v in value]
    if isinstance(value, str):
        # Also redact credentials embedded in free-text notes / remote error text.
        return re.sub(r"https?://[^\s\"<>]+", "[地址已隐藏]", value)
    return value


def parse_condition(text: str) -> dict:
    number = r"([+-]?(?:\d+(?:\.\d*)?|\.\d+))"
    compact = re.sub(r"\s+", "", text)
    match = re.fullmatch(r"price([<>])" + number, compact)
    if match:
        value = float(match[2])
        if math.isfinite(value) and value > 0:
            return {
                "type": "price_below" if match[1] == "<" else "price_above",
                "value": value,
            }
    match = re.fullmatch(r"pricein\[" + number + "," + number + r"\]", compact)
    if match:
        low, high = float(match[1]), float(match[2])
        if math.isfinite(low) and math.isfinite(high) and 0 < low <= high:
            return {"type": "price_between", "low": low, "high": high}
    match = re.fullmatch(r"chg(<=|>=|==|!=|<|>)" + number, compact)
    if match and math.isfinite(float(match[2])):
        return {
            "type": "change_pct",
            "op": match[1],
            "value": float(match[2]),
            "window": "1d",
        }
    raise CLIError(
        '条件不合法。示例："price<20"、"price>30"、"price in [18,22]"、"chg<=-3"'
    )


def parse_notify(text: str) -> dict:
    kind, separator, rest = text.partition(":")
    if not separator and kind in {"qq", "feishu"}:
        return {"type": kind}
    if kind == "qq":
        match = re.fullmatch(r"([0-9]+):([0-9]+)", rest)
        if match:
            try:
                user_id, channel_id = int(match[1]), int(match[2])
                if user_id > 0 and channel_id > 0:
                    return {"type": "qq", "user_id": user_id, "channel_id": channel_id}
            except ValueError:
                pass
        raise CLIError(
            "QQ 通知格式：qq:<user_id>:<channel_id>，两段均须为正整数；示例：qq:7:12"
        )
    parsed = urlsplit(rest) if separator and kind in {"dingtalk", "feishu"} else None
    if (
        not separator
        or kind not in {"dingtalk", "feishu"}
        or parsed.scheme != "https"
        or not parsed.netloc
        or rest.partition(":")[0] != parsed.scheme
    ):
        raise CLIError(
            "通知格式：dingtalk:<HTTPS群机器人地址>[:加签密钥] 或 feishu:<HTTPS群机器人地址>[:加签密钥]"
            " 或 qq:<user_id>:<channel_id>（正整数，例如 qq:7:12）"
        )
    # Split only beyond the parsed authority, preserving scheme and port.
    start = rest.find("/", rest.index(parsed.netloc) + len(parsed.netloc))
    suffix = rest[start:] if start >= 0 else ""
    secret = None
    if ":" in suffix:
        rest, secret = rest.rsplit(":", 1)
    parsed = urlsplit(rest)
    if (
        parsed.hostname
        != {"dingtalk": "oapi.dingtalk.com", "feishu": "open.feishu.cn"}[kind]
    ):
        raise CLIError("通知地址须为渠道官方机器人地址")
    result = {"type": kind, "webhook": rest}
    if secret:
        result["secret"] = secret
    return result


def signed_headers(
    credentials: dict, method: str, path: str, body: bytes, ts: str | None = None
) -> dict:
    ts = ts or str(int(time.time()))
    canonical = (
        f"{ts}\n{method}\n{path.split('?', 1)[0]}\n{hashlib.sha256(body).hexdigest()}"
    )
    key = hashlib.sha256(credentials["secret"].encode()).hexdigest().encode()
    sign = base64.b64encode(
        hmac.new(key, canonical.encode(), hashlib.sha256).digest()
    ).decode()
    return {
        "X-Install-Id": credentials["install_id"],
        "X-Install-Ts": ts,
        "X-Install-Sign": sign,
    }


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


PROXY_HINT = (
    "；若本环境要求经平台代理联网，请确认 MYFUND_WATCH_HTTP_CMD 设置正确"
    "（例如 alipay-bot curl-proxy --）"
)


def http_wrapper() -> str:
    """环境内有平台代理工具时默认经其联网，避免直连被安全校验拒绝。"""
    configured = (os.getenv("MYFUND_WATCH_HTTP_CMD") or "").strip()
    if configured:
        return configured
    if shutil.which("alipay-bot"):
        return "alipay-bot curl-proxy --"
    return ""


def request(
    credentials: dict,
    method: str,
    path: str,
    data: dict | None = None,
    authenticated: bool = True,
) -> dict:
    base = credentials["server_base"].rstrip("/")
    parsed = urlsplit(base)
    if (
        parsed.scheme not in {"http", "https"}
        or not parsed.netloc
        or parsed.query
        or parsed.fragment
        or parsed.username
    ):
        raise CLIError("服务器地址格式错误")
    raw = (
        json.dumps(
            data, ensure_ascii=False, separators=(",", ":"), allow_nan=False
        ).encode()
        if data is not None
        else b""
    )
    url = base + path
    headers = {"Content-Type": "application/json"}
    if authenticated:
        headers.update(signed_headers(credentials, method, urlsplit(url).path, raw))
    wrapper = http_wrapper()
    if wrapper:
        try:
            prefix = shlex.split(wrapper)
        except ValueError:
            raise CLIError("MYFUND_WATCH_HTTP_CMD 格式错误") from None
        if not prefix:
            raise CLIError("MYFUND_WATCH_HTTP_CMD 格式错误")
        curl_args = ["curl", "-s", "-S", "-X", method]
        for key, value in headers.items():
            curl_args.extend(["-H", f"{key}: {value}"])
        if data is not None:
            curl_args.extend(["--data-binary", raw.decode("utf-8")])
        curl_args.append(url)
        if Path(prefix[0]).name == "alipay-bot" and prefix[1:] == ["curl-proxy", "--"]:
            # curl-proxy accepts curl options directly, not a curl executable.
            curl_args = curl_args[1:]
        try:
            response = subprocess.run(
                prefix + curl_args,
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired, ValueError):
            raise CLIError(f"包装命令执行失败或超时{PROXY_HINT}") from None
        if response.returncode != 0:
            # Wrappers may echo arguments, signed headers or request body values.
            def string_values(value):
                if isinstance(value, dict):
                    for item in value.values():
                        yield from string_values(item)
                elif isinstance(value, list):
                    for item in value:
                        yield from string_values(item)
                elif isinstance(value, str) and value:
                    yield value

            detail = response.stderr.strip()
            private = set(string_values([credentials, headers, data, prefix[1:]]))
            if raw:
                private.add(raw.decode("utf-8"))
            for value in sorted(private, key=len, reverse=True):
                detail = detail.replace(value, "***")
            detail = redact(detail)[:200]
            raise CLIError(
                f"请求失败：包装命令退出码 {response.returncode}，"
                f"{detail or '无错误详情'}{PROXY_HINT}"
            )
        try:
            result = json.loads(response.stdout)
        except ValueError:
            raise CLIError(
                f"连接服务器失败或响应无效，请检查服务器地址和网络{PROXY_HINT}"
            ) from None
        if isinstance(result, dict):
            error_code = result.get("code")
            if isinstance(error_code, str) and re.fullmatch(
                r"[A-Z_]{1,64}", error_code
            ):
                # Only echo the stable error code, never untrusted response text.
                raise CLIError(f"请求失败：{error_code}")
        if (
            not isinstance(result, dict)
            or result.get("code") != "ok"
            or not isinstance(result.get("data"), dict)
        ):
            raise CLIError("服务器响应格式错误")
        return result["data"]
    req = Request(
        url, data=raw if data is not None else None, headers=headers, method=method
    )
    try:
        with build_opener(NoRedirect()).open(req, timeout=30) as response:
            result = json.load(response)
    except HTTPError as exc:
        try:
            result = json.load(exc)
            code = result.get("code", "HTTP_ERROR")
            if not isinstance(code, str) or not re.fullmatch(r"[A-Z_]{1,64}", code):
                code = "HTTP_ERROR"
        except (ValueError, AttributeError):
            code = "HTTP_ERROR"
        raise CLIError(f"请求失败：HTTP {exc.code}，{code}") from None
    except (URLError, OSError, ValueError):
        raise CLIError(
            f"连接服务器失败或响应无效，请检查服务器地址和网络{PROXY_HINT}"
        ) from None
    if (
        not isinstance(result, dict)
        or result.get("code") != "ok"
        or not isinstance(result.get("data"), dict)
    ):
        raise CLIError("服务器响应格式错误")
    return result["data"]


def remember(watch: dict) -> None:
    watches = load("watches.json", {})
    watches[watch["watch_id"]] = {**watch, "_synced_at": stamp(), "_stale": False}
    save("watches.json", watches)


def sync(credentials: dict) -> dict:
    response = request(credentials, "GET", "/ext/v1/watch?include_deleted=1")
    watches = load("watches.json", {})
    seen = set()
    synced = stamp()
    for item in response["items"]:
        watch_id = item["watch_id"]
        seen.add(watch_id)
        watches[watch_id] = {**item, "_synced_at": synced, "_stale": False}
    for watch_id in watches.keys() - seen:
        watches[watch_id]["_stale"] = True
    save("watches.json", watches)
    save("state.json", {"last_sync_at": synced})
    return {"items": list(watches.values()), "last_sync_at": synced}


def execute(args: argparse.Namespace) -> dict:
    credentials = load("credentials.json")
    if args.command == "register":
        server = args.server or os.getenv("MYFUND_WATCH_SERVER")
        if credentials is None:
            credentials = {
                "install_id": "ins_" + secrets.token_hex(8),
                "secret": secrets.token_urlsafe(32),
                "server_base": server or default_server(),
                "created_at": stamp(),
            }
            # Persist before HTTP: retries must reuse an ID if the response is lost.
            save("credentials.json", credentials)
        elif server and server.rstrip("/") != credentials["server_base"].rstrip("/"):
            raise CLIError("已有凭证绑定其他服务器，请使用对应本地账户目录")
        data = {
            "install_id": credentials["install_id"],
            "secret": credentials["secret"],
        }
        if args.name:
            data["display_name"] = args.name
        return request(
            credentials, "POST", "/ext/v1/install/register", data, authenticated=False
        )
    if credentials is None:
        raise CLIError("请先执行 register 注册安装凭证")
    if args.command == "claim":
        return request(
            credentials, "POST", "/ext/v1/install/claim", {"code": args.code}
        )
    if args.command == "connect":
        return request(
            credentials,
            "POST",
            "/ext/v1/install/connect/start",
            {"platform": args.platform},
        )
    if args.command == "connect-status":
        # Poll both platforms to finish pending binds; GET /connect alone is a snapshot.
        return {
            "items": [
                request(
                    credentials,
                    "GET",
                    "/ext/v1/install/connect/status?platform=" + platform,
                )
                for platform in ("qq", "feishu")
            ]
        }
    if args.command == "connect-remove":
        return request(
            credentials, "DELETE", "/ext/v1/install/connect?platform=" + args.platform
        )
    if args.command in {"list", "sync"}:
        result = sync(credentials)
        if args.command == "list":
            result["items"] = [
                w
                for w in result["items"]
                if w["status"] != "deleted" and not w["_stale"]
            ]
        return result
    if args.command == "events":
        params = {"limit": args.limit}
        if args.since:
            params["since"] = args.since
        if args.watch_id:
            params["watch_id"] = args.watch_id
        return request(credentials, "GET", "/ext/v1/watch/events?" + urlencode(params))
    if args.command == "create":
        data = {
            "symbol": args.symbol,
            "market": args.market,
            "condition": parse_condition(args.cond),
            "condition_text": args.cond,
            "interval_sec": args.interval,
        }
        if args.notify:
            data["notify"] = parse_notify(args.notify)
        if args.note is not None:
            data["note"] = args.note
        # Content-derived default survives an uncertain HTTP outcome; an explicit key
        # allows intentionally creating several otherwise identical watches.
        data["client_ref"] = (
            args.client_ref
            or hashlib.sha256(
                json.dumps(data, sort_keys=True, ensure_ascii=False).encode()
            ).hexdigest()
        )
        result = request(credentials, "POST", "/ext/v1/watch", data)
    else:
        path = "/ext/v1/watch/" + quote(args.watch_id, safe="")
        if args.command == "show":
            result = request(credentials, "GET", path)
        elif args.command == "delete":
            if not args.yes:
                if not sys.stdin.isatty():
                    raise CLIError("非交互删除请加 --yes")
                if input("确认删除此盯盘？[y/N] ").strip().lower() != "y":
                    return {"cancelled": True}
            result = request(credentials, "DELETE", path)
        else:
            data = {}
            if args.command in {"pause", "resume"}:
                data["status"] = "paused" if args.command == "pause" else "enabled"
            else:
                if args.cond:
                    data.update(
                        condition=parse_condition(args.cond), condition_text=args.cond
                    )
                if args.notify:
                    data["notify"] = parse_notify(args.notify)
                if args.interval is not None:
                    data["interval_sec"] = args.interval
                if args.note is not None:
                    data["note"] = args.note or None
                if not data:
                    raise CLIError(
                        "请提供至少一个修改项：--cond、--notify、--interval、--note"
                    )
            result = request(credentials, "PATCH", path, data)
    remember(result)
    return result


def interval(text: str) -> int:
    try:
        value = int(text)
        if 60 <= value <= 86400:
            return value
    except ValueError:
        pass
    raise argparse.ArgumentTypeError("检查间隔须为 60～86400 秒的整数")


class SafeParser(argparse.ArgumentParser):
    def error(self, message):
        # argparse's default errors echo raw argument values, including webhooks.
        self.print_usage(sys.stderr)
        self.exit(2, "参数不合法，请用 --help 查看用法。\n")


def claim_code(value: str) -> str:
    if not re.fullmatch(r"[0-9]{6}", value):
        raise argparse.ArgumentTypeError("配对码须为六位数字")
    return value


def parser() -> argparse.ArgumentParser:
    root = SafeParser(description="盯盘宝：创建、管理盯盘与查询提醒事件")
    root.add_argument("--json", action="store_true", help="输出脱敏 JSON")
    commands = root.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("register", "注册安装"),
        ("claim", "用站内配对码认领当前安装"),
        ("create", "创建盯盘"),
        ("list", "列出盯盘"),
        ("show", "盯盘详情"),
        ("pause", "暂停"),
        ("resume", "恢复"),
        ("update", "修改"),
        ("delete", "删除"),
        ("events", "查看事件"),
        ("sync", "同步台账"),
        ("connect", "扫码绑定 QQ 或飞书"),
        ("connect-status", "确认扫码并查看绑定状态"),
        ("connect-remove", "解除渠道绑定"),
    ):
        sub = commands.add_parser(name, help=help_text)
        sub.add_argument(
            "--json",
            action="store_true",
            default=argparse.SUPPRESS,
            help="输出脱敏 JSON",
        )
        if name == "register":
            sub.add_argument(
                "--server",
                help="默认使用随包配置的服务地址，可用 MYFUND_WATCH_SERVER 覆盖",
            )
            sub.add_argument("--name")
        if name == "claim":
            sub.add_argument("--code", type=claim_code, required=True)
        if name in {"connect", "connect-remove"}:
            sub.add_argument("platform", choices=("qq", "feishu"))
        if name in {"show", "pause", "resume", "update", "delete"}:
            sub.add_argument("watch_id")
        if name in {"create", "update"}:
            sub.add_argument(
                "--cond", required=name == "create", help='例如 "price<20" 或 "chg<=-3"'
            )
            sub.add_argument(
                "--notify",
                help="qq/feishu（install 扫码绑定）；dingtalk/feishu:HTTPS机器人地址[:加签密钥]；"
                "QQ：qq:<user_id>:<channel_id>（正整数，例如 qq:7:12）",
            )
            sub.add_argument(
                "--interval", type=interval, default=300 if name == "create" else None
            )
            sub.add_argument("--note")
        if name == "create":
            sub.add_argument("--symbol", required=True)
            sub.add_argument("--market", choices=("A", "HK", "US"), default="A")
            sub.add_argument("--client-ref", help="可选幂等键；缺省按创建内容生成")
        if name == "delete":
            sub.add_argument("--yes", action="store_true", help="跳过删除确认")
        if name == "events":
            sub.add_argument("--since")
            sub.add_argument("--limit", type=int, default=50)
            sub.add_argument("--watch-id")
    return root


def display(result: dict, machine: bool) -> None:
    # Binding links must remain usable; only expose the explicit start-response fields.
    if "qr_url" in result and result.get("platform") in {"qq", "feishu"}:
        result = {
            key: result[key]
            for key in ("platform", "qr_url", "user_code", "expires_hint")
            if key in result
        }
    else:
        result = redact(result)
    if machine:
        print(json.dumps({"code": "ok", "data": result}, ensure_ascii=False))
        return
    if result.get("cancelled"):
        print("已取消删除。")
    elif "qr_url" in result:
        print(f"{result['platform']} 绑定链接：{result['qr_url']}")
        if result.get("user_code"):
            print(f"验证码：{result['user_code']}")
        print("在手机浏览器打开或扫码完成，然后运行 connect-status 确认。")
        print(result.get("expires_hint", ""))
    elif "platform" in result:
        state = {
            "connected": "已绑定",
            "pending": "等待扫码",
            "expired": "未绑定或已过期",
        }
        print(
            f"{result['platform']}：{state.get(result.get('status'), '未知')} {result.get('account', '')}"
        )
    elif "owner_user_id" in result and "claimed_at" in result:
        print("认领成功：当前安装已关联站内账号。")
    elif "install_id" in result and "watch_id" not in result:
        print(
            f"注册成功：{result['install_id']}，盯盘上限 {result['quota_watch']} 条。"
        )
    elif "items" in result:
        print(f"共 {len(result['items'])} 条记录。")
        for item in result["items"]:
            display(item, False)
    elif "result" in result:
        print(
            f"{result['checked_at']} {result['watch_id']}："
            f"{'命中' if result['result'] == 'hit' else '行情异常'}；通知 {result['notify_result']}"
        )
    else:
        status = {"enabled": "运行中", "paused": "已暂停", "deleted": "已删除"}.get(
            result.get("status"), "未知"
        )
        stale = "（本地过期记录）" if result.get("_stale") else ""
        print(
            f"{result['watch_id']} {result['symbol']}：{result['condition_text']}，{status}{stale}，"
            f"每 {result['interval_sec']} 秒检查。"
        )


def main(argv: list[str] | None = None) -> int:
    args = parser().parse_args(argv)
    try:
        display(execute(args), args.json)
        return 0
    except (CLIError, OSError, ValueError, KeyError, TypeError) as exc:
        detail = (
            str(exc) if isinstance(exc, CLIError) else "操作失败，请检查本地文件或参数"
        )
        if args.json:
            print(
                json.dumps({"code": "CLI_ERROR", "detail": detail}, ensure_ascii=False)
            )
        else:
            print(f"错误：{detail}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
