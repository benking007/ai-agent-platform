# -*- coding: utf-8 -*-
"""打印一对 mybot Web Push 用的 VAPID 密钥。

不写文件、不改环境。把输出放进部署环境的 MYBOT_VAPID_*，不要提交私钥。
"""
from __future__ import annotations

import base64

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec


def main() -> None:
    key = ec.generate_private_key(ec.SECP256R1())
    private = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode("ascii")
    numbers = key.public_key().public_numbers()
    raw = b"\x04" + numbers.x.to_bytes(32, "big") + numbers.y.to_bytes(32, "big")
    public = base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")
    one_line = private.replace("\n", "\\n")
    print("MYBOT_VAPID_PUBLIC_KEY=" + public)
    print('MYBOT_VAPID_PRIVATE_KEY="' + one_line + '"')
    print("MYBOT_VAPID_SUBJECT=mailto:you@example.com")


if __name__ == "__main__":
    main()
