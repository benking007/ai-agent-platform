#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
邮件发送工具模块（支持附件）

统一邮件出口 — 所有技能通过此模块发送邮件。

配置（2026-05-17 起统一到 Gmail）：
  - SMTP: smtp.gmail.com:465 (SSL)
  - 发件邮箱: ben.wangzj@gmail.com
  - 授权码（优先级）:
      1. IMHUB_SMTP_PASS — agim 已配置的 Gmail 应用密码（推荐，复用）
      2. EMAIL_PASSWORD — 兼容旧 skill 的独立环境变量
  - 默认收件人: ben.wangzj@gmail.com（调用时未指定则发到这个）

旧 QQ 邮箱（20628133@qq.com）的配置已废弃；调用方传入的收件人邮箱不受影响。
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
SENDER_EMAIL = "ben.wangzj@gmail.com"
SENDER_NAME = "月魁-本杰小助理"
SMTP_SERVER = "smtp.gmail.com"
SMTP_PORT = 465  # SSL

# 默认收件人 —— skill 调用时若没传 receiver_email 或显式想发给"自己"时使用。
DEFAULT_RECEIVER = "ben.wangzj@gmail.com"


def _get_password() -> str:
    """
    从环境变量获取 SMTP 授权码。优先用 agim 已配置的 IMHUB_SMTP_PASS
    （Gmail 应用专用密码），回退到独立的 EMAIL_PASSWORD（如果仍有 skill 依赖）。
    """
    pwd = os.environ.get("IMHUB_SMTP_PASS") or os.environ.get("EMAIL_PASSWORD")
    if not pwd:
        raise RuntimeError(
            "邮件授权码未配置。请设置 IMHUB_SMTP_PASS（推荐，与 agim 共用）"
            "或 EMAIL_PASSWORD 环境变量为 Gmail 应用专用密码。"
        )
    return pwd


def send_email_result(subject: str, content: str, receiver_email: str = "",
                      attachments=None) -> tuple[bool, str]:
    """发送邮件，返回 (是否成功, 错误文本)。失败时错误文本不含授权码。"""
    try:
        password = _get_password()
        if not receiver_email:
            receiver_email = DEFAULT_RECEIVER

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

        return True, ""

    except Exception as e:
        return False, str(e)


def send_email_directly(subject: str, content: str, receiver_email: str = "",
                        attachments=None) -> bool:
    """
    发送邮件（所有技能统一调用此函数）。

    Args:
        subject: 邮件主题
        content: 邮件正文（纯文本）
        receiver_email: 收件人邮箱。留空则发到 DEFAULT_RECEIVER。
        attachments: 附件文件路径列表（可选）

    Returns:
        True 成功 / False 失败
    """
    ok, err = send_email_result(subject, content, receiver_email, attachments)
    if ok:
        target = receiver_email or DEFAULT_RECEIVER
        print(f"✅ 邮件已发送 → {target} | 主题: {subject}")
    else:
        print(f"❌ 邮件发送失败: {err}")
    return ok


# 兼容旧调用
class EmailSender:
    """兼容类 — 新代码请直接使用 send_email_directly()"""

    def send_email(self, subject, content, receiver_email="", attachments=None):
        return send_email_directly(subject, content, receiver_email, attachments)


def send_email_with_attachment(subject, content, receiver_email, attachment_paths):
    """兼容函数"""
    return send_email_directly(subject, content, receiver_email, attachment_paths)
