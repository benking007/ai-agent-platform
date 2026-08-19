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
import threading
from pathlib import Path
from typing import Iterator

log = logging.getLogger("fin-data.aspd.pdf")

# 同一时刻只允许一个 LRU 清扫线程在跑——并发触发时后来者直接跳过。
# 不用 Lock.acquire(blocking=False) 因为我们要在请求线程里 0 等待返回。
_sweep_lock = threading.Lock()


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


def _do_sweep() -> dict:
    """**同步**执行 LRU 清扫——目录全扫 + 删旧文件。

    上界：单次最多删 1000 个文件，防止意外大清扫卡住调用者太久。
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


def lru_sweep_sync() -> dict:
    """**同步**版本：直接跑 `_do_sweep` 并返回结果。

    适用于：测试、CLI / 后台脚本主动清理、单元测试断言。
    生产路由不要直接调它（会阻塞请求线程），改用 `lru_sweep_if_over()`。
    """
    return _do_sweep()


def _run_sweep_background() -> None:
    """daemon 线程入口：拿锁尝试清扫，结束自动释放。"""
    acquired = _sweep_lock.acquire(blocking=False)
    if not acquired:
        # 已经有清扫在跑，跳过
        log.debug("aspd.pdf.lru.skip_concurrent another sweep is running")
        return
    try:
        _do_sweep()
    except Exception as e:  # noqa: BLE001 — 后台 daemon 不能让异常逃出
        log.warning("aspd.pdf.lru.background_failed err=%s", e)
    finally:
        _sweep_lock.release()


def lru_sweep_if_over() -> dict:
    """**异步**触发：路由层调用入口，立即返回，清扫在 daemon 线程里跑。

    避免缓存接近上限时第一个写入用户在请求线程里背几秒删文件的锅。
    返回的 dict 现在表示"是否触发"而不是"清了多少"：
      - `{"triggered": True}` = 已派一个后台 sweeper（结果不可知，看日志）
      - `{"triggered": False, "reason": "..."}` = 没派（已有 sweeper 在跑 / 容量未到阈值）

    需要看清扫结果的场景请用 `lru_sweep_sync()`。
    """
    # 先做一次快速 size 检查（IO 但比请求加几秒删文件便宜），不超就不派 thread
    try:
        cap_mb = _env_int("ASPD_PDF_CACHE_MAX_MB", 5 * 1024)
        used_mb = _dir_size_bytes(cache_root()) // (1024 * 1024)
        if used_mb <= cap_mb:
            return {"triggered": False, "reason": "under_cap",
                    "used_mb": used_mb, "cap_mb": cap_mb}
    except Exception as e:  # noqa: BLE001 — 探测阶段异常不挡主流程
        log.warning("aspd.pdf.lru.size_check_failed err=%s", e)
        return {"triggered": False, "reason": f"size_check_error: {e}"}

    if _sweep_lock.locked():
        return {"triggered": False, "reason": "already_running"}

    t = threading.Thread(
        target=_run_sweep_background,
        name="aspd-pdf-lru-sweep",
        daemon=True,
    )
    t.start()
    log.info("aspd.pdf.lru.dispatched used_mb=%d cap_mb=%d", used_mb, cap_mb)
    return {"triggered": True, "used_mb": used_mb, "cap_mb": cap_mb}
