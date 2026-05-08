#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
邮件发送工具模块（支持附件）

统一邮件出口 — 所有技能通过此模块发送邮件。
配置：
  - 发件邮箱: 20628133@qq.com（QQ 邮箱 SMTP）
  - 授权码: EMAIL_PASSWORD 环境变量
"""

import os
import smtplib
import ssl
from email import encoders
from email.header import Header
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr

# ---- 配置 ----
SENDER_EMAIL = "20628133@qq.com"
SENDER_NAME = "月魁-本杰小助理"
SMTP_SERVER = "smtp.qq.com"
SMTP_PORT = 465  # SSL


def _get_password() -> str:
    """从环境变量获取 SMTP 授权码"""
    pwd = os.environ.get("EMAIL_PASSWORD")
    if not pwd:
        raise RuntimeError(
            "邮件授权码未配置。请设置 EMAIL_PASSWORD 环境变量（QQ 邮箱 SMTP 授权码）"
        )
    return pwd


def send_email_directly(subject: str, content: str, receiver_email: str,
                        attachments=None) -> bool:
    """
    发送邮件（所有技能统一调用此函数）。

    Args:
        subject: 邮件主题
        content: 邮件正文（纯文本）
        receiver_email: 收件人邮箱
        attachments: 附件文件路径列表（可选）

    Returns:
        True 成功 / False 失败
    """
    try:
        password = _get_password()

        msg = MIMEMultipart()
        msg["From"] = formataddr(
            (Header(SENDER_NAME, "utf-8").encode(), SENDER_EMAIL)
        )
        msg["To"] = receiver_email
        msg["Subject"] = Header(subject, "utf-8")
        msg.attach(MIMEText(content, "plain", "utf-8"))

        # 附件
        for fpath in (attachments or []):
            if not os.path.isfile(fpath):
                print(f"⚠️ 附件不存在，跳过: {fpath}")
                continue
            with open(fpath, "rb") as f:
                part = MIMEBase("application", "octet-stream")
                part.set_payload(f.read())
            encoders.encode_base64(part)
            part.add_header(
                "Content-Disposition",
                f'attachment; filename="{os.path.basename(fpath)}"',
            )
            msg.attach(part)

        ctx = ssl.create_default_context()
        with smtplib.SMTP_SSL(SMTP_SERVER, SMTP_PORT, context=ctx) as server:
            server.login(SENDER_EMAIL, password)
            server.sendmail(SENDER_EMAIL, receiver_email, msg.as_string())

        print(f"✅ 邮件已发送 → {receiver_email} | 主题: {subject}")
        return True

    except Exception as e:
        print(f"❌ 邮件发送失败: {e}")
        return False


# 兼容旧调用
class EmailSender:
    """兼容类 — 新代码请直接使用 send_email_directly()"""

    def send_email(self, subject, content, receiver_email, attachments=None):
        return send_email_directly(subject, content, receiver_email, attachments)


def send_email_with_attachment(subject, content, receiver_email, attachment_paths):
    """兼容函数"""
    return send_email_directly(subject, content, receiver_email, attachment_paths)
