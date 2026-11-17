#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""PDF 下载 + MinerU 转 Markdown。最终结果是 Markdown，不解析数字。"""

from __future__ import annotations

import os
import re
import subprocess
import sys

from . import common

NAME = "pdf"
DOWNLOADS = os.path.join(common.SKILL_DIR, "downloads")

MINERU_SKILL = os.path.normpath(
    os.path.join(
        os.path.expanduser("~"),
        ".cursor",
        "skills",
        "mineru-pdf-extractor",
    )
)
MINERU_SCRIPT = os.path.join(MINERU_SKILL, "scripts", "mineru_extractor.py")
MINERU_CONFIG = os.path.join(MINERU_SKILL, "config.json")

SOURCES = ("wsts-forecast", "sia", "seaj-wwsems", "taiwan-value", "caict")


def _slug(name):
    s = re.sub(r"[^\w\-.]+", "_", name, flags=re.U).strip("_")
    return s[:80] or "document"


def _ensure_mineru():
    if not os.path.isfile(MINERU_SCRIPT):
        raise RuntimeError(
            f"未找到 mineru-pdf-extractor：{MINERU_SCRIPT}\n"
            "请安装该 skill 后再跑 pdf 命令。"
        )
    if not os.path.isfile(MINERU_CONFIG):
        raise RuntimeError(
            f"未找到 MinerU 配置：{MINERU_CONFIG}\n"
            "在 mineru-pdf-extractor 目录填写 config.json（MINERU_TOKEN）。"
        )


def download_pdf(url, out_path=None, referer=None):
    if not out_path:
        slug = _slug(url.rstrip("/").split("/")[-1])
        if not slug.lower().endswith(".pdf"):
            slug += ".pdf"
        out_path = os.path.join(DOWNLOADS, slug)
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)
    headers = {"Referer": referer} if referer else None
    raw, ctype, final = common.http_get_bytes(url, headers=headers, timeout=90)
    if not raw.startswith(b"%PDF"):
        raise RuntimeError(f"下载结果不是 PDF：{final} content-type={ctype}")
    with open(out_path, "wb") as f:
        f.write(raw)
    return os.path.abspath(out_path), final


def mineru_to_markdown(pdf_path, md_path):
    """调用 mineru-pdf-extractor skill，把本地 PDF 转成 Markdown。"""
    _ensure_mineru()
    pdf_path = os.path.abspath(pdf_path)
    md_path = os.path.abspath(md_path)
    os.makedirs(os.path.dirname(md_path) or ".", exist_ok=True)
    cmd = [
        sys.executable,
        MINERU_SCRIPT,
        "--config",
        MINERU_CONFIG,
        "extract",
        pdf_path,
        "--source-method",
        "local",
        "--output",
        md_path,
    ]
    result = subprocess.run(cmd, cwd=MINERU_SKILL)
    if result.returncode != 0 or not os.path.isfile(md_path):
        raise RuntimeError(
            f"MinerU 转换失败。请先检查：python {MINERU_SCRIPT} check-config --config {MINERU_CONFIG}"
        )
    return md_path


def resolve_source(source, url=None, file_path=None):
    """定位 PDF：--file / --url / 具名数据源。返回 (local_pdf, source_url, title)。"""
    if file_path:
        if not os.path.isfile(file_path):
            raise RuntimeError(f"找不到本地 PDF：{file_path}")
        return os.path.abspath(file_path), None, os.path.basename(file_path)

    source = (source or "").strip().lower()
    if url:
        local, final = download_pdf(url)
        return local, final, os.path.basename(local)

    if source == "wsts-forecast":
        from . import wsts as wsts_p
        pdf_url = wsts_p.forecast_pdf_url()
        local, final = download_pdf(pdf_url, referer=wsts_p.FORECAST_PAGE)
        return local, final, "WSTS forecast"

    if source == "sia":
        from . import sia as sia_p
        pdf_url = sia_p.latest_pdf_url()
        local, final = download_pdf(pdf_url)
        return local, final, "SIA GSR"

    if source == "seaj-wwsems":
        from . import seaj as seaj_p
        pdf_url = seaj_p.wwsems_pdf_url()
        local, final = download_pdf(pdf_url, referer=seaj_p.PAGE)
        return local, final, "SEAJ World Wide SEMS"

    if source == "taiwan-value":
        from . import taiwan as taiwan_p
        dest = os.path.join(DOWNLOADS, "tsia_newsletter.pdf")
        local, title, final = taiwan_p.latest_newsletter_pdf(dest)
        return local, final, title

    if source == "caict":
        raise RuntimeError(
            "信通院目录页无稳定列表接口。请给白皮书 PDF 直链：\n"
            "  python scripts/tech.py pdf caict --url http://www.caict.ac.cn/kxyj/qwfb/bps/.../P0xxxx.pdf"
        )

    raise RuntimeError(
        f"未知 PDF 源 {source!r}。可用：{'|'.join(SOURCES)}，或 --url / --file"
    )


def extract(source=None, url=None, file_path=None, out_path=None):
    source_l = (source or "").strip().lower()
    if not file_path and not url:
        if source_l == "wsts-forecast":
            from . import wsts as wsts_p
            if not wsts_p.forecast_pdf_url():
                html = common.http_get_text(wsts_p.FORECAST_PAGE)
                return common.handoff_unparsed(
                    html=html,
                    stem="wsts-forecast-list",
                    url=wsts_p.FORECAST_PAGE,
                    reason="WSTS 预测页正则未找到 PDF，请阅读页面全文。",
                )
        if source_l == "seaj-wwsems":
            from . import seaj as seaj_p
            if not seaj_p.wwsems_pdf_url():
                html = common.http_get_text(seaj_p.PAGE)
                return common.handoff_unparsed(
                    html=html,
                    stem="seaj-wwsems-list",
                    url=seaj_p.PAGE,
                    reason="SEAJ 统计页正则未找到 World Wide SEMS PDF，请阅读页面全文。",
                )
    local, src_url, title = resolve_source(source, url=url, file_path=file_path)
    if not out_path:
        base = os.path.splitext(os.path.basename(local))[0]
        out_path = os.path.join(DOWNLOADS, base + ".md")
    md_path = mineru_to_markdown(local, out_path)
    with open(md_path, "r", encoding="utf-8") as f:
        markdown = f.read()
    row = {
        "title": title,
        "pdf": local,
        "url": src_url,
        "markdown_file": md_path,
        "chars": len(markdown),
        "markdown": markdown,
    }
    meta = {
        "converter": "mineru-pdf-extractor",
        "note": "最终结果是 MinerU 输出的 Markdown，不是结构化数字。",
        "count": 1,
    }
    return [row], meta
