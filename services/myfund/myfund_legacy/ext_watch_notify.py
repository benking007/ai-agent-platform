"""Install 私聊与 webhook sender；兼容旧 QQ 站内引用。"""

from __future__ import annotations

import json
import time
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from . import ext_watch_connect as connect
from app.ext_watch_store import WatchError, validate_notify
from app.notify import dingtalk_webhook_sign, feishu_webhook_sign
from app.notify import send_notification as site_send_notification


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def send_notification(config: dict, text: str, *, install: str | None = None) -> str:
    try:
        config = validate_notify(config)
    except WatchError:
        return "failed:invalid_notify"
    if set(config) == {"type"}:
        if not install:
            return "failed:invalid_notify"
        try:
            sender = connect.send_qq if config["type"] == "qq" else connect.send_feishu
            sender(install, text)
            return "ok"
        except connect.ConnectError as exc:
            return f"failed:{exc}"
        except WatchError as exc:
            return f"failed:{exc.code}"
        except Exception as exc:  # noqa: BLE001 - credentials never escape in error text
            return f"failed:{type(exc).__name__}"
    if config["type"] == "qq":
        try:
            result = site_send_notification(
                user_id=config["user_id"],
                kind="watch_alert",
                payload={"title": "盯盘宝提醒", "body": text, "link": ""},
                channel_id=config["channel_id"],
                ignore_enabled=False,
                max_attempts=1,
            )
            if result.get("ok") is True:
                return "ok"
            return f"failed:{result.get('error') or result.get('reason') or 'unknown'}"
        except Exception as exc:  # noqa: BLE001 - QQ failures must not escape the sender.
            return f"failed:{type(exc).__name__}"
    result = "failed:network"
    for _attempt in range(2):
        url, secret = config["webhook"], config.get("secret")
        if config["type"] == "dingtalk":
            body = {
                "msgtype": "markdown",
                "markdown": {"title": "盯盘宝提醒", "text": text},
            }
            if secret:
                ts = str(int(time.time() * 1000))
                parts = urlsplit(url)
                query = [
                    (k, v)
                    for k, v in parse_qsl(parts.query)
                    if k not in ("timestamp", "sign")
                ]
                # Existing helper already URL-encodes the signature; do not encode it twice.
                signed = (
                    urlencode(query)
                    + f"&timestamp={ts}&sign={dingtalk_webhook_sign(ts, secret)}"
                )
                url = urlunsplit(parts._replace(query=signed))
        else:
            body = {"msg_type": "text", "content": {"text": text}}
            if secret:
                ts = str(int(time.time()))
                body.update(timestamp=ts, sign=feishu_webhook_sign(ts, secret))
        request = Request(
            url,
            data=json.dumps(body, ensure_ascii=False).encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        try:
            with build_opener(NoRedirect()).open(request, timeout=10) as response:
                payload = json.load(response)
            code = (
                payload.get("errcode")
                if config["type"] == "dingtalk"
                else payload.get("code", payload.get("StatusCode"))
            )
            if type(code) is int and code == 0:
                return "ok"
            result = (
                f"failed:{code}"
                if type(code) is int and abs(code) < 10**16
                else "failed:response"
            )
        except HTTPError as exc:
            result = f"failed:http_{exc.code}"
        except (URLError, OSError, TimeoutError):
            result = "failed:network"
        except (ValueError, TypeError, AttributeError):
            result = "failed:response"
    return result
