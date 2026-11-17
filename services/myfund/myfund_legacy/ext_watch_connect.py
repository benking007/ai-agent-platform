"""Install 独立的官方扫码协议与私聊发送，不访问站内通知表。"""

from __future__ import annotations

import base64
import json
import secrets
from urllib.parse import parse_qsl, quote, urlencode, urlsplit, urlunsplit

import httpx
from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app import ext_watch_store as store
from app.secret_store import decrypt_secret

QQ_CONNECT_HOST = "https://q.qq.com"
QQ_CONNECT_QR_TMPL = (
    "https://q.qq.com/qqbot/openclaw/connect.html?task_id={task_id}&source=myfund&_wv=2"
)
QQ_TOKEN_URL = "https://bots.qq.com/app/getAppAccessToken"
FEISHU_ACCOUNTS_URL = "https://accounts.feishu.cn"
FEISHU_LARK_ACCOUNTS_URL = "https://accounts.larksuite.com"
FEISHU_REGISTRATION_PATH = "/oauth/v1/app/registration"
FEISHU_TOKEN_URL = (
    "https://open.feishu.cn/open-apis/auth/v3/tenant_access_token/internal"
)
FEISHU_MESSAGE_URL = (
    "https://open.feishu.cn/open-apis/im/v1/messages?receive_id_type=open_id"
)


class ConnectError(RuntimeError):
    """Only local, non-sensitive reason codes may cross the API/sender boundary."""


def _post(
    url: str, body: dict, *, form: bool = False, headers=None
) -> tuple[int, dict]:
    try:
        with httpx.Client(timeout=10.0, follow_redirects=False) as client:
            response = client.post(
                url,
                **({"data": body} if form else {"json": body}),
                headers=headers,
            )
        # Preserve status even when an HTTP error body isn't JSON (notably QQ 401).
        try:
            payload = response.json()
        except ValueError:
            if response.status_code >= 400:
                return response.status_code, {}
            raise ConnectError("response") from None
        if not isinstance(payload, dict):
            if response.status_code >= 400:
                return response.status_code, {}
            raise ConnectError("response")
        return response.status_code, payload
    except httpx.HTTPError:
        raise ConnectError("network") from None


def _http_ok(status: int) -> None:
    if not 200 <= status < 300:
        raise ConnectError(f"http_{status}")


def _required(body: dict, key: str) -> str:
    value = body.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ConnectError("response")
    return value


def _qq_post(path: str, body: dict) -> dict:
    status, payload = _post(QQ_CONNECT_HOST + path, body)
    _http_ok(status)
    if type(payload.get("retcode")) is not int or payload["retcode"] != 0:
        raise ConnectError("qq_retcode")
    data = payload.get("data")
    if not isinstance(data, dict):
        raise ConnectError("response")
    return data


def qq_create_bind_task() -> dict:
    key = base64.b64encode(secrets.token_bytes(32)).decode("ascii")
    data = _qq_post("/lite/create_bind_task", {"key": key})
    task_id = _required(data, "task_id")
    return {
        "task_id": task_id,
        "key": key,
        "qr_url": QQ_CONNECT_QR_TMPL.format(task_id=quote(task_id, safe="")),
    }


def qq_poll(task_id: str) -> dict:
    return _qq_post("/lite/poll_bind_result", {"task_id": task_id})


def qq_decrypt_secret(encrypted: str, key: str) -> str:
    try:
        key_bytes = base64.b64decode(key, validate=True)
        blob = base64.b64decode(encrypted, validate=True)
        if len(key_bytes) != 32 or len(blob) < 28:
            raise ValueError
        return AESGCM(key_bytes).decrypt(blob[:12], blob[12:], None).decode("utf-8")
    except (ValueError, TypeError, InvalidTag):
        raise ConnectError("decrypt") from None


def _feishu_post(body: dict, domain: str = "feishu") -> dict:
    base = FEISHU_LARK_ACCOUNTS_URL if domain == "lark" else FEISHU_ACCOUNTS_URL
    status, result = _post(base + FEISHU_REGISTRATION_PATH, body, form=True)
    # OAuth device authorization reports pending/expired as HTTP 400.
    if status != 400 or "error" not in result:
        _http_ok(status)
    return result


def feishu_begin() -> dict:
    data = _feishu_post(
        {
            "action": "begin",
            "archetype": "PersonalAgent",
            "auth_method": "client_secret",
            "request_user_info": "open_id",
        }
    )
    device_code = _required(data, "device_code")
    parsed = urlsplit(_required(data, "verification_uri_complete"))
    if (
        parsed.scheme != "https"
        or parsed.hostname
        not in (
            "accounts.feishu.cn",
            "accounts.larksuite.com",
            "open.feishu.cn",
            "open.larksuite.com",
        )
        or parsed.username
        or parsed.password
        or parsed.port not in (None, 443)
    ):
        raise ConnectError("response")
    query = dict(parse_qsl(parsed.query))
    query.update({"from": "oc_onboard", "tp": "ob_cli_app"})
    return {
        "device_code": device_code,
        "qr_url": urlunsplit(parsed._replace(query=urlencode(query))),
        "user_code": str(data.get("user_code") or ""),
    }


def feishu_poll(device_code: str, domain: str = "feishu") -> dict:
    data = _feishu_post(
        {"action": "poll", "device_code": device_code, "tp": "ob_cli_app"}, domain
    )
    user = data.get("user_info") or {}
    if not isinstance(user, dict):
        raise ConnectError("response")
    if user.get("tenant_brand") == "lark" and domain != "lark":
        return {"status": "switch_domain"}
    if data.get("client_id") and data.get("client_secret"):
        return {
            "status": "connected",
            "client_id": _required(data, "client_id"),
            "client_secret": _required(data, "client_secret"),
            "user_info": {"open_id": _required(user, "open_id")},
        }
    error = data.get("error", "")
    if error in ("", "authorization_pending", "slow_down"):
        return {"status": "pending"}
    if error in ("expired_token", "access_denied"):
        return {"status": "expired"}
    raise ConnectError("feishu_poll")


def _public(platform: str, row: dict) -> dict:
    connected = store.connection_bound(row, platform)
    pending = bool(row[store.CONNECT_COLUMNS[platform][3]])
    openid = row[store.CONNECT_COLUMNS[platform][2]] or ""
    return {
        "platform": platform,
        "status": "connected" if connected else "pending" if pending else "expired",
        "account": (openid[: min(4, len(openid) - 1)] + "***") if connected else "",
    }


def start(install_id: str, platform: str) -> dict:
    store.connect_platform(platform)
    if platform == "qq":
        task = qq_create_bind_task()
        values = {"qq_bind_task_id": task["task_id"], "qq_bind_key": task["key"]}
    else:
        task = feishu_begin()
        values = {
            "fs_bind_device_code": json.dumps(
                {
                    "device_code": task["device_code"],
                    "domain": "feishu",
                }
            )
        }
    store.write_connection(install_id, platform, values)
    result = {
        "platform": platform,
        "qr_url": task["qr_url"],
        "expires_hint": "请尽快完成，链接过期后重新运行 connect " + platform,
    }
    if platform == "feishu":
        result["user_code"] = task["user_code"]
    return result


def status(install_id: str, platform: str) -> dict:
    row = store.read_connection(install_id, platform)
    public = _public(platform, row)
    if public["status"] != "pending":
        return public
    values = {}
    if platform == "qq":
        result = qq_poll(row["qq_bind_task_id"])
        state = result.get("status", 0)
        if state in (0, 1):
            return public
        if state == 2:
            secret = qq_decrypt_secret(
                _required(result, "bot_encrypt_secret"),
                decrypt_secret(row["qq_bind_key"]),
            )
            if not secret:
                raise ConnectError("response")
            values = {
                "qq_app_id": _required(result, "bot_appid"),
                "qq_secret_enc": secret,
                "qq_user_openid": _required(result, "user_openid"),
            }
        elif state != 3:
            raise ConnectError("response")
    else:
        task = json.loads(decrypt_secret(row["fs_bind_device_code"]))
        result = feishu_poll(task["device_code"], task["domain"])
        if result["status"] == "switch_domain":
            task["domain"] = "lark"
            values = {"fs_bind_device_code": json.dumps(task)}
        elif result["status"] == "pending":
            return public
        elif result["status"] == "connected":
            values = {
                "fs_app_id": result["client_id"],
                "fs_secret_enc": result["client_secret"],
                "fs_user_openid": result["user_info"]["open_id"],
            }
    store.write_connection(install_id, platform, values, expected=row)
    return _public(platform, store.read_connection(install_id, platform))


def listing(install_id: str) -> dict:
    return {
        "items": [
            _public(platform, store.read_connection(install_id, platform))
            for platform in store.CONNECT_COLUMNS
        ]
    }


def remove(install_id: str, platform: str) -> dict:
    store.clear_connection(install_id, platform)
    return {"platform": platform, "status": "expired", "account": ""}


def _message_ok(status: int, payload: dict, *, require_code: bool = False) -> None:
    _http_ok(status)
    code = payload.get("code")
    if code is None and not require_code:
        return
    if type(code) is int and code == 0:
        return
    raise ConnectError(
        str(code) if type(code) is int and abs(code) < 10**16 else "response"
    )


def send_qq(install_id: str, text: str) -> None:
    app_id, secret, openid = store.connection_credentials(install_id, "qq")
    # Token is scoped to this send; 401 discards it and obtains a fresh token once.
    for attempt in range(2):
        code, payload = _post(QQ_TOKEN_URL, {"appId": app_id, "clientSecret": secret})
        _message_ok(code, payload)
        token = _required(payload, "access_token")
        code, payload = _post(
            "https://api.sgroup.qq.com/v2/users/"
            + quote(openid, safe="")
            + "/messages",
            {"msg_type": 0, "content": text},
            headers={"Authorization": f"QQBot {token}", "X-Union-Appid": app_id},
        )
        if code == 401 and attempt == 0:
            continue
        _message_ok(code, payload)
        return


def send_feishu(install_id: str, text: str) -> None:
    app_id, secret, openid = store.connection_credentials(install_id, "feishu")
    code, payload = _post(FEISHU_TOKEN_URL, {"app_id": app_id, "app_secret": secret})
    _message_ok(code, payload, require_code=True)
    token = _required(payload, "tenant_access_token")
    code, payload = _post(
        FEISHU_MESSAGE_URL,
        {
            "receive_id": openid,
            "msg_type": "text",
            "content": json.dumps({"text": text}, ensure_ascii=False),
        },
        headers={"Authorization": f"Bearer {token}"},
    )
    _message_ok(code, payload, require_code=True)
