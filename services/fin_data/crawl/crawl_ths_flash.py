"""
同花快讯增量爬虫：按日期写入 data/ths_flash/YYYY-MM-DD.json，增量去重。

数据源：同花顺 news.10jqka.com.cn（与 WzSLinker 站内「同花快讯」一致）。
状态：data/ths_flash/state.json 记录 last_crawl_date，每次从上一次日期起抓增量。

用法：
  python3 crawl_ths_flash.py                    # 增量抓取（默认）
  python3 crawl_ths_flash.py --init-days 7       # 首次或回填：从 7 天前起抓
  python3 crawl_ths_flash.py --no-verify-ssl      # 本地 SSL 异常时使用
"""

import argparse
import json
import os
import ssl
import sys
import time
from datetime import date, datetime, timedelta, timezone
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

try:  # 支持直跑脚本与 ``import crawl.crawl_ths_flash``。
    import _repo_root  # type: ignore
except ModuleNotFoundError:  # pragma: no cover - 仅包导入路径需要
    from crawl import _repo_root  # type: ignore  # noqa: F401

API_URL = "https://news.10jqka.com.cn/app/flash/flashnews/v1/list"
REFERER = "https://wzslinker.hrfocus.top/"
USER_AGENT = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
BEIJING_TZ = timezone(timedelta(hours=8))
PARTIAL_SUCCESS_COVERAGE_DAYS = 3
FIN_DATA_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_DATA_DIR = os.path.join(FIN_DATA_ROOT, "data", "ths_flash")
DATA_DIR_ENV = "FIN_DATA_THS_FLASH_DATA_DIR"


def _data_dir():
    """Return the one canonical daily/state directory, independent of cwd."""
    configured = (os.getenv(DATA_DIR_ENV) or DEFAULT_DATA_DIR).strip()
    return os.path.abspath(os.path.expanduser(configured))


def _state_path():
    return os.path.join(_data_dir(), "state.json")


def _daily_path(date_str: str):
    return os.path.join(_data_dir(), f"{date_str}.json")


def create_ssl_ctx(verify: bool):
    if verify:
        return None
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    return ctx


def fetch_page(
    seq: int, tag_id: int = -21101, verify_ssl: bool = True, retries: int = 3
) -> dict:
    url = f"{API_URL}?seq={seq}&tagId={tag_id}"
    req = Request(url, headers={"Referer": REFERER, "User-Agent": USER_AGENT})
    ctx = create_ssl_ctx(verify_ssl)
    last_err = None
    for attempt in range(max(1, retries)):
        try:
            with urlopen(req, timeout=15, context=ctx) as resp:
                return json.loads(resp.read().decode())
        except HTTPError as e:
            last_err = e
            if e.code not in (429, 500, 502, 503, 504) or attempt >= retries - 1:
                raise
            time.sleep(min(30, (2**attempt) * 2))
        except URLError as e:
            last_err = e
            if attempt >= retries - 1:
                raise
            time.sleep(min(30, (2**attempt) * 2))
    raise RuntimeError(f"请求失败: {last_err}")


def ts_to_date_str(create_time_ts: int) -> str:
    """将 createTime（秒级）转为北京时间日期 YYYY-MM-DD。"""
    dt = datetime.fromtimestamp(create_time_ts, tz=BEIJING_TZ)
    return dt.strftime("%Y-%m-%d")


def load_state() -> dict:
    path = _state_path()
    if not os.path.isfile(path):
        return {}
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_state(last_crawl_date: str, last_run: str, last_error: str = ""):
    os.makedirs(_data_dir(), exist_ok=True)
    path = _state_path()
    payload = {"last_crawl_date": last_crawl_date, "last_run": last_run}
    if last_error:
        payload["last_error"] = last_error
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def load_daily(date_str: str) -> list:
    path = _daily_path(date_str)
    if not os.path.isfile(path):
        return []
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return data.get("items", [])


def save_daily(date_str: str, items: list):
    """按日期保存，items 按 createTime 升序、以 id 去重。"""
    os.makedirs(_data_dir(), exist_ok=True)
    by_id = {item["id"]: item for item in items}
    merged = sorted(by_id.values(), key=lambda x: x.get("createTime", 0))
    payload = {
        "date": date_str,
        "source": "10jqka_flash",
        "updated_at": datetime.now(BEIJING_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00"),
        "count": len(merged),
        "items": merged,
    }
    path = _daily_path(date_str)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(payload, f, ensure_ascii=False, indent=2)


def _coverage_days(observed_dates: set[str]) -> int:
    """Return the calendar span covered by consecutively fetched pages."""
    if len(observed_dates) < 2:
        return 0
    try:
        oldest = date.fromisoformat(min(observed_dates))
        newest = date.fromisoformat(max(observed_dates))
    except ValueError:
        return 0
    return max(0, (newest - oldest).days)


def _can_finish_partial(incremental: bool, observed_dates: set[str]) -> bool:
    return (
        incremental and _coverage_days(observed_dates) >= PARTIAL_SUCCESS_COVERAGE_DAYS
    )


def _persist_page(items: list, boundary: str) -> tuple[set[str], set[str], bool]:
    """Persist one fetched page before the caller requests the next page.

    Returns ``(observed_dates, updated_dates, seen_before_boundary)``.  All
    valid item dates contribute to coverage, while only dates at/after the
    requested boundary are written.
    """
    observed_dates: set[str] = set()
    page_by_date: dict[str, list] = {}
    seen_before_boundary = False
    for item in items:
        ct = item.get("createTime")
        if ct is None:
            continue
        date_str = ts_to_date_str(ct)
        observed_dates.add(date_str)
        if date_str < boundary:
            seen_before_boundary = True
            continue
        page_by_date.setdefault(date_str, []).append(item)

    updated_dates: set[str] = set()
    for date_str, page_items in page_by_date.items():
        existing = load_daily(date_str)
        save_daily(date_str, existing + page_items)
        updated_dates.add(date_str)
    return observed_dates, updated_dates, seen_before_boundary


def crawl(
    incremental: bool,
    last_crawl_date: str,
    init_days: int,
    verify_ssl: bool,
    request_interval: float,
):
    """抓取快讯并按日合并写入。

    每一页在请求下一页前落盘。若增量抓取已从最新数据向前连续覆盖至少
    ``PARTIAL_SUCCESS_COVERAGE_DAYS`` 天，窗口边界的空页或解析/请求失败会
    作为部分成功返回，由 ``main`` 将 state 推进到实际写入的最大日期。

    返回 ``(total_fetched, dates_updated, boundary, partial_reason)``。
    """
    if not incremental or not last_crawl_date:
        from datetime import timedelta as td

        start = datetime.now(BEIJING_TZ).date() - td(days=init_days)
        last_crawl_date = start.strftime("%Y-%m-%d")

    seq = 0
    total_fetched = 0
    observed_dates: set[str] = set()
    dates_updated: set[str] = set()
    partial_reason = ""

    while True:
        try:
            data = fetch_page(seq, verify_ssl=verify_ssl)
        except Exception as e:
            if _can_finish_partial(incremental, observed_dates):
                partial_reason = f"分页异常: {e}"
                break
            raise RuntimeError(f"请求失败: {e}") from e

        if not isinstance(data, dict):
            error = RuntimeError(
                f"响应解析失败: expected object, got {type(data).__name__}"
            )
            if _can_finish_partial(incremental, observed_dates):
                partial_reason = str(error)
                break
            raise error
        if data.get("status_code") != 0:
            error = RuntimeError(f"接口异常: {data.get('status_msg', data)}")
            if _can_finish_partial(incremental, observed_dates):
                partial_reason = str(error)
                break
            raise error

        page_payload = data.get("data") or {}
        if not isinstance(page_payload, dict):
            error = RuntimeError("响应解析失败: data 不是对象")
            if _can_finish_partial(incremental, observed_dates):
                partial_reason = str(error)
                break
            raise error
        lst = page_payload.get("list", [])
        if not isinstance(lst, list):
            error = RuntimeError("响应解析失败: data.list 不是列表")
            if _can_finish_partial(incremental, observed_dates):
                partial_reason = str(error)
                break
            raise error
        if not lst:
            # 首屏空表示当前确实无数据；已有数据时，只有覆盖到请求边界或
            # 已满足保底窗口才可正常结束，避免窗口外 state 再次死锁。
            if observed_dates and min(observed_dates) > last_crawl_date:
                if _can_finish_partial(incremental, observed_dates):
                    partial_reason = "分页到达上游空页窗口边界"
                    break
                raise RuntimeError(
                    "分页提前遇到空列表，尚未覆盖 state 边界且不足 "
                    f"{PARTIAL_SUCCESS_COVERAGE_DAYS} 天"
                )
            break

        total_fetched += len(lst)
        seqs = [item.get("seq") for item in lst if item.get("seq") is not None]
        min_seq = min(seqs) if seqs else None
        page_dates, page_updates, seen_old = _persist_page(lst, last_crawl_date)
        observed_dates.update(page_dates)
        dates_updated.update(page_updates)

        if seen_old:
            break
        if min_seq is None:
            error = RuntimeError("响应解析失败: 本页没有可用于翻页的 seq")
            if _can_finish_partial(incremental, observed_dates):
                partial_reason = str(error)
                break
            raise error
        if min_seq == seq:
            error = RuntimeError(f"分页停滞: seq 未前进 ({seq})")
            if _can_finish_partial(incremental, observed_dates):
                partial_reason = str(error)
                break
            raise error
        # 分页：用本页最小 seq 请求更早的一页
        seq = min_seq
        time.sleep(request_interval)

    return total_fetched, sorted(dates_updated), last_crawl_date, partial_reason


def main():
    ap = argparse.ArgumentParser(description="同花快讯增量爬虫，按日存 JSON")
    ap.add_argument(
        "--init-days",
        type=int,
        default=0,
        help="首次/回填：从今天起往前抓 N 天（0=仅增量）",
    )
    ap.add_argument("--no-verify-ssl", action="store_true", help="跳过 SSL 证书校验")
    ap.add_argument(
        "--interval", type=float, default=1.0, help="每页请求间隔秒数，默认 1"
    )
    ap.add_argument(
        "--data-dir",
        default=None,
        help=(
            "daily/state 共用目录；默认 services/fin_data/data/ths_flash，"
            f"也可用 {DATA_DIR_ENV} 覆盖"
        ),
    )
    args = ap.parse_args()
    if args.data_dir:
        os.environ[DATA_DIR_ENV] = args.data_dir

    state = load_state()
    last_crawl_date = state.get("last_crawl_date", "")
    incremental = args.init_days <= 0 and bool(last_crawl_date)
    if not incremental and args.init_days <= 0:
        args.init_days = 1  # 至少抓今天

    try:
        total, dates_updated, _boundary, partial_reason = crawl(
            incremental=incremental,
            last_crawl_date=last_crawl_date,
            init_days=args.init_days,
            verify_ssl=not args.no_verify_ssl,
            request_interval=args.interval,
        )
    except Exception as e:  # noqa: BLE001 - CLI 必须记录所有失败并返回非零
        print("抓取失败:", e)
        try:
            save_state(
                last_crawl_date or state.get("last_crawl_date", ""),
                datetime.now(BEIJING_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00"),
                last_error=str(e),
            )
        except Exception as state_error:  # noqa: BLE001 - 原异常仍是主失败
            print(f"保存失败状态时出错: {state_error}")
        return 1

    # 更新状态：已覆盖到的最大日期；并将更新过的日期同步到 SQLite（Web UI 从库查）
    if dates_updated:
        new_last = max(dates_updated)
        save_state(
            new_last, datetime.now(BEIJING_TZ).strftime("%Y-%m-%dT%H:%M:%S+08:00")
        )
        print(f"本次拉取 {total} 条，合并去重后更新日期: {', '.join(dates_updated)}")
        print(f"状态已更新: last_crawl_date={new_last}")
        if partial_reason:
            print(
                "已连续覆盖最新往前至少 "
                f"{PARTIAL_SUCCESS_COVERAGE_DAYS} 天，按部分成功退出: {partial_reason}"
            )
        try:
            from core.db import upsert_items

            synced_total = 0
            for date_str in dates_updated:
                items = load_daily(date_str)
                if items:
                    n = upsert_items(items, date_str)
                    synced_total += n
            if synced_total:
                print(
                    f"已同步到数据库: {synced_total} 条，日期: {', '.join(dates_updated)}"
                )
        except Exception as e:  # noqa: BLE001 - JSON 已持久化，DB 同步允许降级
            print(f"同步数据库时出错（JSON 已保存）: {e}")
    else:
        print("本次无新数据写入")

    return 0


if __name__ == "__main__":
    sys.exit(main())
