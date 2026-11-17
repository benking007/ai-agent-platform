# -*- coding: utf-8 -*-
"""落库密钥字段的对称加密：``model.api_key`` 与通知通道 ``config`` 里的密钥。

口令来自 ``MYFUND_KEY_ENC_KEY``（``config.KEY_ENC_KEY``）：

- 未配置（本地开发，需 ``MYFUND_ALLOW_DEV_SECRET=1`` 才能启动）：读写都是明文直通，
  行为与加密落地前完全一致。
- 已配置：新写入一律 AES-256-GCM 密文（前缀 ``enc:v1:``）；读侧对历史明文与密文都
  透明；``init_db`` 启动时调用 :func:`migrate_plaintext_secrets` 把存量明文一次性转
  为密文。密钥通过 SHA-256 从口令派生，口令变更后旧密文无法解密——读侧会给出明确
  提示并要求在管理页重新填写，而不是静默当作空值继续用。
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
from typing import Any, Mapping

from . import config

logger = logging.getLogger(__name__)

ENC_PREFIX = "enc:v1:"
_KEY_DOMAIN = b"myfund:key-enc:v1:"
_NONCE_BYTES = 12

# 通知通道 config JSON 中需要加密的密钥字段（含各平台别名）。临时绑定令牌
# （qr_session / qq_connect_key / feishu_connect_device_code）同样是 bearer 型凭据。
CHANNEL_SECRET_KEYS: frozenset[str] = frozenset(
    {
        "authCode",
        "appSecret",
        "app_secret",
        "botToken",
        "bot_token",
        "secret",
        "clientSecret",
        "client_secret",
        "qr_session",
        "qq_connect_key",
        "feishu_connect_device_code",
    }
)


class SecretDecryptError(ValueError):
    """密文无法解密：口令变更、数据损坏或当前进程未配置口令。"""


def _passphrase() -> str:
    # 运行期读 config 而不是 import 期缓存，便于测试与进程内覆盖。
    return str(getattr(config, "KEY_ENC_KEY", "") or "").strip()


def encryption_enabled() -> bool:
    return bool(_passphrase())


def _derive_key(passphrase: str) -> bytes:
    return hashlib.sha256(_KEY_DOMAIN + passphrase.encode("utf-8")).digest()


def is_encrypted(value: Any) -> bool:
    return isinstance(value, str) and value.startswith(ENC_PREFIX)


def encrypt_secret(plain: Any) -> str:
    """明文 → ``enc:v1:`` 密文；空值原样返回空串；未配置口令时明文直通。"""

    text = "" if plain is None else str(plain)
    if not text or is_encrypted(text):
        return text
    passphrase = _passphrase()
    if not passphrase:
        return text
    from cryptography.hazmat.primitives.ciphers.aead import AESGCM

    nonce = os.urandom(_NONCE_BYTES)
    sealed = AESGCM(_derive_key(passphrase)).encrypt(nonce, text.encode("utf-8"), None)
    return ENC_PREFIX + base64.urlsafe_b64encode(nonce + sealed).decode("ascii")


def decrypt_secret(value: Any) -> str:
    """密文 → 明文；非密文（历史明文）原样返回。解密失败抛 :class:`SecretDecryptError`。"""

    text = "" if value is None else str(value)
    if not is_encrypted(text):
        return text
    passphrase = _passphrase()
    if not passphrase:
        raise SecretDecryptError(
            "当前进程未配置 MYFUND_KEY_ENC_KEY，无法解密已加密的密钥"
        )
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        raw = base64.urlsafe_b64decode(text[len(ENC_PREFIX) :].encode("ascii"))
        nonce, sealed = raw[:_NONCE_BYTES], raw[_NONCE_BYTES:]
        return (
            AESGCM(_derive_key(passphrase)).decrypt(nonce, sealed, None).decode("utf-8")
        )
    except Exception as exc:  # noqa: BLE001 - 统一为业务侧可识别的异常
        raise SecretDecryptError(
            "密钥无法解密：MYFUND_KEY_ENC_KEY 已变更或数据损坏，请重新填写"
        ) from exc


def try_decrypt_secret(value: Any) -> str | None:
    """解密失败返回 ``None`` 而不抛异常，供展示/判空等非关键路径使用。"""

    try:
        return decrypt_secret(value)
    except SecretDecryptError:
        return None


def encrypt_config_secrets(config_dict: Mapping[str, Any] | None) -> dict[str, Any]:
    """返回副本：``CHANNEL_SECRET_KEYS`` 中的非空字符串字段转密文。"""

    out = dict(config_dict or {})
    if not encryption_enabled():
        return out
    for key in CHANNEL_SECRET_KEYS:
        value = out.get(key)
        if isinstance(value, str) and value and not is_encrypted(value):
            out[key] = encrypt_secret(value)
    return out


def decrypt_config_secrets(config_dict: Mapping[str, Any] | None) -> dict[str, Any]:
    """返回副本：密文字段解密；无法解密的字段置空并记 warning（UI 显示为未配置）。"""

    out = dict(config_dict or {})
    for key in CHANNEL_SECRET_KEYS:
        value = out.get(key)
        if not is_encrypted(value):
            continue
        plain = try_decrypt_secret(value)
        if plain is None:
            logger.warning(
                "notification channel secret %s cannot be decrypted; "
                "treating as unset (MYFUND_KEY_ENC_KEY changed?)",
                key,
            )
            out[key] = ""
        else:
            out[key] = plain
    return out


def config_has_plaintext_secret(config_dict: Mapping[str, Any] | None) -> bool:
    return any(
        isinstance((config_dict or {}).get(key), str)
        and (config_dict or {}).get(key)
        and not is_encrypted((config_dict or {}).get(key))
        for key in CHANNEL_SECRET_KEYS
    )


def migrate_plaintext_secrets(conn) -> dict[str, int]:
    """启动期一次性把存量明文密钥转密文；未配置口令时不做任何事。

    返回 ``{"model": n, "notification_channel": m}``。任何单表失败只记日志，
    不阻断启动——旧明文继续可读（读侧透明），下次启动会再次尝试。
    """

    counts = {"model": 0, "notification_channel": 0}
    if not encryption_enabled():
        return counts

    try:
        rows = conn.execute(
            "SELECT id, api_key FROM model WHERE api_key IS NOT NULL AND api_key <> ''"
        ).fetchall()
        for row in rows:
            current = row["api_key"]
            if is_encrypted(current):
                continue
            conn.execute(
                "UPDATE model SET api_key = ? WHERE id = ? AND api_key = ?",
                (encrypt_secret(current), int(row["id"]), current),
            )
            counts["model"] += 1
    except Exception:  # noqa: BLE001 - 旧库无表/无列时跳过
        logger.warning("model.api_key encryption migration skipped", exc_info=True)

    try:
        rows = conn.execute(
            "SELECT id, config FROM notification_channel "
            "WHERE config IS NOT NULL AND config <> ''"
        ).fetchall()
        for row in rows:
            try:
                parsed = json.loads(row["config"])
            except (TypeError, ValueError):
                continue
            if not isinstance(parsed, dict) or not config_has_plaintext_secret(parsed):
                continue
            conn.execute(
                "UPDATE notification_channel SET config = ? WHERE id = ? AND config = ?",
                (
                    json.dumps(encrypt_config_secrets(parsed), ensure_ascii=False),
                    int(row["id"]),
                    row["config"],
                ),
            )
            counts["notification_channel"] += 1
    except Exception:  # noqa: BLE001
        logger.warning(
            "notification_channel secret encryption migration skipped", exc_info=True
        )

    if counts["model"] or counts["notification_channel"]:
        logger.info(
            "encrypted plaintext secrets at startup: model=%s notification_channel=%s",
            counts["model"],
            counts["notification_channel"],
        )
    return counts
