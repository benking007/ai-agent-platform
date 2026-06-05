"""ASPD PDF 缓存：落盘 + LRU 清理。

研报 PDF / 公告 PDF 体积偏大（单份 0.5-3 MB，一只股累计几十-百 MB）。
直接 stream 给客户端每次都重抓 → 容易被东财封 IP。落本地复用是必要的。

存储布局：
  <ASPD_CACHE_ROOT>/research/<info_code>.pdf
  <ASPD_CACHE_ROOT>/cninfo/<announce_id>.pdf   (Week 2)

ASPD_CACHE_ROOT 默认 ~/.fin-data/aspd-cache，可通过 env 覆盖。

LRU 策略：每次写入完检查目录总大小，超过 ASPD_PDF_CACHE_MAX_MB 时按
mtime 升序删旧文件，直到回到 cap 的 80%（避免每次写都清扫）。
默认 cap = 5 GB。

不做事务 / 不做锁：同一文件名并发写最差是后写覆盖（PDF 内容相同），
LRU 清扫并发竞争最差是少删一个文件，下次再清。简单胜过完美。
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Iterator

log = logging.getLogger("fin-data.aspd.pdf")


def _env_int(name: str, default: int) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        v = int(raw)
    except ValueError:
        return default
    return v if v > 0 else default


def cache_root() -> Path:
    """缓存根目录。lazy — 首次调用时确认存在 + 权限。"""
    default = os.path.expanduser("~/.fin-data/aspd-cache")
    root = Path(os.getenv("ASPD_CACHE_ROOT", default))
    root.mkdir(parents=True, exist_ok=True)
    return root


def research_pdf_path(info_code: str) -> Path:
    """研报 PDF 缓存路径。info_code 只允许字母数字（防 path traversal）。"""
    safe = "".join(c for c in info_code if c.isalnum())
    if not safe:
        raise ValueError(f"invalid info_code: {info_code!r}")
    dir_ = cache_root() / "research"
    dir_.mkdir(parents=True, exist_ok=True)
    return dir_ / f"{safe}.pdf"


def _iter_cached_files(root: Path) -> Iterator[Path]:
    """递归列出所有 .pdf 缓存文件。"""
    if not root.is_dir():
        return
    for sub in root.rglob("*.pdf"):
        if sub.is_file():
            yield sub


def _dir_size_bytes(root: Path) -> int:
    return sum(f.stat().st_size for f in _iter_cached_files(root))


def lru_sweep_if_over() -> dict:
    """如果缓存超过 cap，按 mtime 升序删旧文件，直到回到 cap * 0.8。

    返回 {"removed": N, "freed_mb": M, "still_used_mb": K}。
    `removed`==0 表示没触发清扫（多数情况）。

    上界：单次最多删 1000 个文件，防止意外大清扫卡住 caller。
    """
    cap_mb = _env_int("ASPD_PDF_CACHE_MAX_MB", 5 * 1024)  # 5 GB
    cap_bytes = cap_mb * 1024 * 1024
    target_bytes = int(cap_bytes * 0.8)

    root = cache_root()
    used = _dir_size_bytes(root)
    if used <= cap_bytes:
        return {"removed": 0, "freed_mb": 0, "still_used_mb": used // (1024 * 1024)}

    files = sorted(_iter_cached_files(root), key=lambda f: f.stat().st_mtime)
    removed = 0
    freed = 0
    for f in files:
        if used - freed <= target_bytes:
            break
        if removed >= 1000:
            break
        try:
            sz = f.stat().st_size
            f.unlink()
            freed += sz
            removed += 1
        except OSError as e:
            log.warning("aspd.pdf.lru.skip path=%s err=%s", f, e)
    log.info(
        "aspd.pdf.lru.swept removed=%d freed_mb=%d still_used_mb=%d cap_mb=%d",
        removed, freed // (1024 * 1024), (used - freed) // (1024 * 1024), cap_mb,
    )
    return {
        "removed": removed,
        "freed_mb": freed // (1024 * 1024),
        "still_used_mb": (used - freed) // (1024 * 1024),
    }
