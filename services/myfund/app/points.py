# -*- coding: utf-8 -*-
"""用户点数账户、充值与按 token 计费。"""

from __future__ import annotations

import logging
import math
import os
import sqlite3
import threading
import time
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Optional

from . import config
from .db import get_conn, table_columns
from .orchestration_core import billable_input_tokens, normalize_usage

# Pricing scheme B（Flash 基准）：目录缺省 / 缺行回落价。
DEFAULT_INPUT_PRICE = 0.57
DEFAULT_OUTPUT_PRICE = 2.30
# price_per_1k_* 列名是历史名称，表结构不改。
# 扣点：round(计费输入 / TOKENS_PER_PRICE_UNIT × 入价)
#     + round(输出 / TOKENS_PER_PRICE_UNIT × 出价)。
# 有效单位是点 / 2000 token。round 沿用 Python 内建（半数向偶数）。
TOKENS_PER_PRICE_UNIT = 2000
DEFAULT_SIGNUP_BONUS = 2000

OVERDRAFT_ABS_DEFAULT = 500
OVERDRAFT_RATIO_DEFAULT = 0.25
BALANCE_FLOOR_DEFAULT = -500
ESTIMATE_SAFETY_DEFAULT = 1.3
ESTIMATE_USER_SAMPLE_N = 20
ESTIMATE_USER_MIN_SAMPLES = 3
SURFACE_POINT_FLOOR = {
    "chat": 800,
    "expert": 800,
    "mybot_local": 800,
    "automation": 400,
    "workflow": 400,
    "aux": 20,
}
CHAT_DEEP_POINT_FLOOR = 2000

logger = logging.getLogger(__name__)

_RESERVATIONS: dict[str, tuple[int, int]] = {}
_RESERVATIONS_LOCK = threading.Lock()
_reserved_column_known: bool | None = None

# 同一 user 的积分变更在本进程内排队。锁字典本身用 guard 保护，避免并发创建两把锁。
# 用 RLock：扣费/结算入口若在已持有该用户锁时再进入 ensure 或 release（或重试重入），
# 不可重入的 Lock 会把本线程卡死。当前这几个入口互不嵌套，RLock 用来杜绝自锁。
#
# 当前部署是 uvicorn 单进程单 worker（config 拒绝 WORKERS>1），这把锁足够挡住
# 同一进程里两个 18:00 任务对同一行的 S→X 升级。多 worker / 多进程时各进程的锁
# 互不可见，必须改成 DB 层串行化（例如 GET_LOCK(user_id)，或所有连接都先
# SELECT ... FOR UPDATE，且不再对已存在行 INSERT IGNORE）。
_USER_ACCOUNT_LOCKS: dict[int, threading.RLock] = {}
_USER_ACCOUNT_LOCKS_GUARD = threading.Lock()

# 1213 deadlock，1205 lock wait timeout。db_engine._run 明确不重试单条 SQL，
# 因为 InnoDB 已经回滚整个事务；这里重放的是完整的 ensure_points_for_run。
_INNODB_LOCK_CODES = frozenset({1205, 1213})
_INNODB_LOCK_BACKOFF_SEC = (0.05, 0.15, 0.45)


def _user_account_lock(user_id: int) -> threading.RLock:
    """返回该 user 的进程内账户锁（不存在则创建）。"""
    uid = int(user_id)
    with _USER_ACCOUNT_LOCKS_GUARD:
        lock = _USER_ACCOUNT_LOCKS.get(uid)
        if lock is None:
            lock = threading.RLock()
            _USER_ACCOUNT_LOCKS[uid] = lock
        return lock


def _is_retryable_innodb_lock_error(exc: BaseException) -> bool:
    """只重试带 1213/1205 错误码的 OperationalError，其它错误原样抛出。"""
    if not isinstance(exc, sqlite3.OperationalError):
        return False
    args = getattr(exc, "args", ())
    code = args[0] if args else None
    return isinstance(code, int) and code in _INNODB_LOCK_CODES


def _retry_innodb_lock(op_name: str, user_id: int, fn):
    """1213/1205 时重放 ``fn`` 整个事务，最多 3 次，退避 50/150/450ms。

    次数用尽后抛出最后一次的原始异常，不包装。``fn`` 在失败时必须已经回滚，
    且不能留下会让下一次重放跳过或叠加预留/扣点的内存状态。
    """
    max_retries = len(_INNODB_LOCK_BACKOFF_SEC)
    for attempt in range(max_retries + 1):
        try:
            return fn()
        except sqlite3.OperationalError as exc:
            if not _is_retryable_innodb_lock_error(exc) or attempt >= max_retries:
                raise
            delay = _INNODB_LOCK_BACKOFF_SEC[attempt]
            logger.warning(
                "points %s lock retry user_id=%s attempt=%s/%s code=%s",
                op_name,
                int(user_id),
                attempt + 1,
                max_retries,
                exc.args[0],
            )
            time.sleep(delay)
    raise RuntimeError("points lock retry exhausted")


class InsufficientPointBalanceError(ValueError):
    """An adjustment would violate the non-negative balance invariant."""


class InsufficientPointsError(ValueError):
    """consume 应扣大于可用余额，或跑前预估拦截。

    未入账的不足（aux / 默认 consume）不写流水，同一 ref_id 可在充值后重放。
    """

    def __init__(self, message: str, *, estimate: RunPointsEstimate | None = None):
        super().__init__(message)
        self.estimate = estimate


@dataclass(frozen=True)
class RunPointsEstimate:
    points: int
    input_tokens: int
    output_tokens: int
    cached_input_tokens: int
    model_key: str
    source: str
    sample_n: int
    balance: int
    available: int
    reserved: int = 0
    surface: str = ""


def overdraft_abs() -> int:
    return _env_int("MYFUND_OVERDRAFT_ABS", OVERDRAFT_ABS_DEFAULT, minimum=0)


def overdraft_ratio() -> float:
    return _env_float("MYFUND_OVERDRAFT_RATIO", OVERDRAFT_RATIO_DEFAULT, minimum=0.0)


def balance_floor() -> int:
    return _env_int("MYFUND_BALANCE_FLOOR", BALANCE_FLOOR_DEFAULT)


def estimate_safety() -> float:
    return max(1.0, _env_float("MYFUND_ESTIMATE_SAFETY", ESTIMATE_SAFETY_DEFAULT, minimum=1.0))


def _signup_bonus_points() -> int:
    raw = os.getenv(
        "MYFUND_SIGNUP_BONUS_POINTS",
        str(getattr(config, "MYFUND_SIGNUP_BONUS_POINTS", DEFAULT_SIGNUP_BONUS)),
    )
    try:
        return max(0, int(raw))
    except (TypeError, ValueError):
        return DEFAULT_SIGNUP_BONUS


def _env_int(name: str, default: int, *, minimum: int | None = None) -> int:
    raw = os.getenv(name, str(default))
    try:
        value = int(raw)
    except (TypeError, ValueError):
        value = default
    if minimum is not None:
        return max(minimum, value)
    return value


def _env_float(name: str, default: float, *, minimum: float | None = None) -> float:
    raw = os.getenv(name, str(default))
    try:
        value = float(raw)
    except (TypeError, ValueError):
        value = default
    if not math.isfinite(value):
        value = default
    if minimum is not None:
        return max(minimum, value)
    return value


def reset_reserved_column_cache() -> None:
    global _reserved_column_known
    _reserved_column_known = None


def _has_reserved_column(conn: sqlite3.Connection) -> bool:
    global _reserved_column_known
    if _reserved_column_known is not None:
        return _reserved_column_known
    try:
        cols = table_columns(conn, "user_point_account")
        _reserved_column_known = bool(cols) and "reserved" in cols
    except Exception:  # noqa: BLE001 - missing table/column is a soft fallback
        _reserved_column_known = False
    return _reserved_column_known


def ensure_user_point_reserved_column(conn: sqlite3.Connection | None = None) -> None:
    """幂等补 ``user_point_account.reserved``；无 DDL 权限时只记日志。"""

    def apply(owned: sqlite3.Connection) -> None:
        cols = table_columns(owned, "user_point_account")
        if not cols or "reserved" in cols:
            return
        from .db import _is_mysql_conn

        decl = (
            "BIGINT NOT NULL DEFAULT 0"
            if _is_mysql_conn(owned)
            else "INTEGER NOT NULL DEFAULT 0"
        )
        try:
            owned.execute(f"ALTER TABLE user_point_account ADD COLUMN reserved {decl}")
        except Exception as exc:  # noqa: BLE001 - production account may lack ALTER
            logger.warning("user_point_account.reserved unavailable: %s", exc)
            return
        reset_reserved_column_cache()

    if conn is not None:
        apply(conn)
        return
    try:
        with get_conn() as owned:
            apply(owned)
    except Exception as exc:  # noqa: BLE001 - startup must not die on ledger ALTER
        logger.warning("user_point_account.reserved ensure skipped: %s", exc)


def _ensure_account(conn: sqlite3.Connection, user_id: int) -> None:
    """确保账户行存在。已有行不改余额。

    MySQL 先 ``SELECT ... FOR UPDATE``：行已在则直接持有 X 锁并返回，不再
    ``INSERT OR IGNORE``（到 MySQL 上是 INSERT IGNORE）。INSERT IGNORE 碰到已存在行
    会给重复键加 S 锁，紧接着 ``_lock_account`` 的 UPDATE 要把 S 升级成 X。两个事务
    同时卡在这一步就会 1213。不存在才插入，结果与原来的 INSERT OR IGNORE 相同。
    SQLite 没有 FOR UPDATE，保持 INSERT OR IGNORE。
    """
    user_id = int(user_id)
    from .db import _is_mysql_conn

    if _is_mysql_conn(conn):
        locked = conn.execute(
            "SELECT user_id FROM user_point_account WHERE user_id = ? FOR UPDATE",
            (user_id,),
        ).fetchone()
        if locked is not None:
            return
    if _has_reserved_column(conn):
        conn.execute(
            "INSERT OR IGNORE INTO user_point_account "
            "(user_id, balance, total_granted, reserved, updated_at) "
            "VALUES (?, 0, 0, 0, datetime('now'))",
            (user_id,),
        )
        return
    conn.execute(
        "INSERT OR IGNORE INTO user_point_account "
        "(user_id, balance, total_granted, updated_at) "
        "VALUES (?, 0, 0, datetime('now'))",
        (user_id,),
    )


def _balance_from_conn(conn: sqlite3.Connection, user_id: int) -> int:
    row = conn.execute(
        "SELECT balance FROM user_point_account WHERE user_id = ?", (int(user_id),)
    ).fetchone()
    return int(row["balance"] or 0) if row is not None else 0


def _account_snapshot(conn: sqlite3.Connection, user_id: int) -> tuple[int, int]:
    if _has_reserved_column(conn):
        row = conn.execute(
            "SELECT balance, reserved FROM user_point_account WHERE user_id = ?",
            (int(user_id),),
        ).fetchone()
        if row is None:
            return 0, 0
        return int(row["balance"] or 0), max(0, int(row["reserved"] or 0))
    return _balance_from_conn(conn, user_id), 0


def _lock_account(conn: sqlite3.Connection, user_id: int) -> None:
    """Serialize all ledger and balance mutations for one account.

    A no-op UPDATE obtains the InnoDB row lock and also starts a SQLite write
    transaction.  This makes the subsequent balance read authoritative until
    the ledger and account update commit together.

    本进程内还要先拿到 ``_user_account_lock``。否则两个事务可以同时停在
    INSERT IGNORE 的 S 锁上，再一起把这行升级成 X 锁（1213）。
    """
    conn.execute(
        "UPDATE user_point_account SET balance = balance WHERE user_id = ?",
        (int(user_id),),
    )


def get_balance(user_id: int) -> int:
    """读取账户账面余额；没有账户的老用户按 0 点处理。可为负。"""
    try:
        with get_conn() as conn:
            return _balance_from_conn(conn, user_id)
    except sqlite3.OperationalError:
        # 兼容尚未执行 init_db 的极老库；正式请求会由 lifespan 建表。
        return 0


def get_reserved(user_id: int) -> int:
    try:
        with get_conn() as conn:
            return _account_snapshot(conn, user_id)[1]
    except sqlite3.OperationalError:
        return 0


def get_available(user_id: int) -> int:
    """可用余额 = 账面余额 - 预留；禁止再用 max(0, balance) 当闸门。"""
    try:
        with get_conn() as conn:
            balance, reserved = _account_snapshot(conn, user_id)
            return balance - reserved
    except sqlite3.OperationalError:
        return 0


def require_paid_run_balance(user_id: int) -> int:
    """付费自动化开始前检查可用余额；0 点 / 欠费不得开跑。"""
    available = get_available(user_id)
    if available <= 0:
        balance = get_balance(user_id)
        raise InsufficientPointsError(
            format_insufficient_points_message(0, balance, available)
        )
    return available


def format_insufficient_points_message(
    estimated: int, balance: int, available: int
) -> str:
    if available < 0:
        return (
            f"账户欠费 {abs(available)} 点，预估消耗 {int(estimated)} 点，"
            f"当前余额 {int(balance)} 点，请先充值"
        )
    return (
        f"预估消耗 {int(estimated)} 点，当前余额 {int(balance)} 点，请充值后再试"
    )


def http_insufficient_points_body(
    exc: InsufficientPointsError, *, surface: str
) -> dict[str, Any]:
    estimate = exc.estimate
    if estimate is not None:
        return {
            "detail": str(exc),
            "code": "insufficient_points",
            "estimated_points": estimate.points,
            "balance": estimate.balance,
            "available": estimate.available,
            "surface": estimate.surface or surface,
        }
    return {
        "detail": str(exc),
        "code": "insufficient_points",
        "surface": surface,
    }


BYOK_ESTIMATE_SOURCE = "byok"


def _model_prices(conn: sqlite3.Connection, model_key: str) -> tuple[float, float]:
    from .user_llm_keys import is_byok_model_key

    # The user's own provider bills BYOK tokens; platform points stay untouched.
    if is_byok_model_key(model_key):
        return 0.0, 0.0
    try:
        row = conn.execute(
            "SELECT price_per_1k_input, price_per_1k_output FROM model WHERE key = ?",
            (str(model_key or ""),),
        ).fetchone()
    except sqlite3.OperationalError:
        row = None
    if row is None:
        return DEFAULT_INPUT_PRICE, DEFAULT_OUTPUT_PRICE

    def safe_price(value: Any, fallback: float) -> float:
        try:
            number = float(value)
        except (TypeError, ValueError):
            return fallback
        return number if math.isfinite(number) and number >= 0 else fallback

    return (
        safe_price(row["price_per_1k_input"], DEFAULT_INPUT_PRICE),
        safe_price(row["price_per_1k_output"], DEFAULT_OUTPUT_PRICE),
    )


def _token_count(value: Any) -> int:
    try:
        if isinstance(value, bool):
            return 0
        return max(0, int(value))
    except (TypeError, ValueError, OverflowError):
        return 0


def estimate_usage_tokens(
    usage: Any, prompt: str = "", answer: str = ""
) -> tuple[int, int]:
    """优先使用真实 token；缺失字段按字符数 / 4 估算。"""
    normalized = normalize_usage(usage) or {}
    estimated_input = max(1, len(str(prompt or "")) // 4)
    estimated_output = max(1, len(str(answer or "")) // 4)
    input_tokens = (
        normalized["input_tokens"] if "input_tokens" in normalized else estimated_input
    )
    output_tokens = (
        normalized["output_tokens"]
        if "output_tokens" in normalized
        else estimated_output
    )
    return max(0, int(input_tokens)), max(0, int(output_tokens))


def estimate_usage_tokens_with_cache(
    usage: Any, prompt: str = "", answer: str = ""
) -> tuple[int, int, int]:
    """Return real input/output totals plus the cached subset of real input."""
    input_tokens, output_tokens = estimate_usage_tokens(usage, prompt, answer)
    normalized = normalize_usage(usage) or {}
    cached = min(input_tokens, _token_count(normalized.get("cached_input_tokens")))
    return input_tokens, output_tokens, cached


def aggregate_usage_by_model(
    records: Iterable[Mapping[str, Any]],
) -> dict[str, dict[str, int]]:
    """Aggregate parent/child usage without applying the billing discount.

    Records may carry ``model`` next to a flat usage object, or expose the
    provider fields directly.  Keeping real and cached tokens separate lets the
    existing 50% discount be applied exactly once at charge time.
    """
    totals: dict[str, dict[str, int]] = {}
    for record in records:
        if not isinstance(record, Mapping):
            continue
        raw_usage = record.get("usage")
        usage = normalize_usage(raw_usage if isinstance(raw_usage, dict) else record)
        if usage is None:
            continue
        model = str(record.get("model") or "configured-default").strip()
        model = model or "configured-default"
        item = totals.setdefault(
            model,
            {
                "input_tokens": 0,
                "output_tokens": 0,
                "cached_input_tokens": 0,
                "calls": 0,
            },
        )
        item["input_tokens"] += _token_count(usage.get("input_tokens"))
        item["output_tokens"] += _token_count(usage.get("output_tokens"))
        item["cached_input_tokens"] += min(
            _token_count(usage.get("input_tokens")),
            _token_count(usage.get("cached_input_tokens")),
        )
        item["calls"] += max(1, _token_count(record.get("calls")))
    return totals


def _configured_cache_discount_percent() -> int:
    try:
        from .automation_config import get_automation_config

        return max(0, min(100, int(get_automation_config().cache_discount_percent)))
    except Exception:  # noqa: BLE001 - billing must retain a safe code default
        return 50


def _surface_ref_clause(
    surface: str, *, mysql: bool = False
) -> tuple[str, tuple[Any, ...]]:
    key = str(surface or "").strip().lower()
    if key == "chat":
        return "ref_id LIKE ?", ("myfund-dx-%",)
    if key == "expert":
        return "ref_id LIKE ?", ("exp_%",)
    if key in {"automation", "workflow"}:
        numeric = (
            "ref_id REGEXP '^[0-9]+$'"
            if mysql
            else "ref_id GLOB '[0-9]*'"
        )
        return (
            f"(ref_id LIKE ? OR ({numeric} AND ref_id NOT LIKE '%:%'))",
            ("automation:%",),
        )
    return (
        (
            "(ref_id LIKE ? OR ref_id LIKE ? OR ref_id LIKE ? OR "
            "ref_id LIKE ? OR ref_id LIKE ? OR ref_id LIKE ?)"
        ),
        ("sum:%", "prompt-draft-%", "gen:%", "judge:%", "build:%", "creator:%"),
    )


def _p75(values: list[int]) -> int:
    if not values:
        return 0
    ordered = sorted(int(item) for item in values)
    idx = max(0, min(len(ordered) - 1, math.ceil(0.75 * len(ordered)) - 1))
    return max(0, ordered[idx])


def _surface_floor(surface: str, hint: Mapping[str, Any] | None) -> int:
    key = str(surface or "").strip().lower()
    extra = hint or {}
    mode = str(extra.get("mode") or extra.get("research_depth") or "").strip().lower()
    if key == "chat" and mode in {
        "deep_research",
        "orchestrated",
        "deep",
        "high",
    }:
        return CHAT_DEEP_POINT_FLOOR
    return SURFACE_POINT_FLOOR.get(key, SURFACE_POINT_FLOOR["aux"])


def _points_from_prices(
    charged_input: float,
    output_tokens: float,
    price_input: float,
    price_output: float,
) -> int:
    """把已折算的计费 token 按目录价换成点数。除数是 TOKENS_PER_PRICE_UNIT。"""
    unit = float(TOKENS_PER_PRICE_UNIT)
    return int(
        round(float(charged_input) / unit * float(price_input))
        + round(float(output_tokens) / unit * float(price_output))
    )


def _points_from_tokens(
    conn: sqlite3.Connection,
    model_key: str,
    input_tokens: int,
    output_tokens: int,
    cached_input_tokens: int,
    *,
    implied_per_1k: float = 0.0,
) -> int:
    """按现价估算点数。

    ``implied_per_1k`` 名称保留。它的单位与目录价一致：点 /
    ``TOKENS_PER_PRICE_UNIT`` token（2000）。只在入价和出价都 <= 0 时使用。
    ``estimate_run_points`` 用同一除数从流水反推，所以这条兜底换回的点数
    不随除数改变。
    """
    price_input, price_output = _model_prices(conn, model_key)
    discount = _configured_cache_discount_percent()
    charged_input = billable_input_tokens(
        input_tokens, cached_input_tokens, discount
    )
    if price_input <= 0 and price_output <= 0 and implied_per_1k > 0:
        billable_units = (charged_input + output_tokens) / float(
            TOKENS_PER_PRICE_UNIT
        )
        return max(0, int(round(billable_units * implied_per_1k)))
    return _points_from_prices(
        charged_input, output_tokens, price_input, price_output
    )


def _history_token_samples(
    conn: sqlite3.Connection,
    *,
    user_id: int | None,
    surface: str,
    limit: int,
    recent_days: int | None = None,
) -> list[tuple[int, int, int, int]]:
    from .db import _is_mysql_conn

    clause, params = _surface_ref_clause(surface, mysql=_is_mysql_conn(conn))
    where = ["type = 'consume'", "tokens_input IS NOT NULL", clause]
    values: list[Any] = list(params)
    if user_id is not None:
        where.append("user_id = ?")
        values.append(int(user_id))
    if recent_days is not None:
        from .db import _is_mysql_conn

        if _is_mysql_conn(conn):
            where.append("created_at >= DATE_SUB(NOW(), INTERVAL ? DAY)")
        else:
            where.append("created_at >= datetime('now', ?)")
            values.append(f"-{int(recent_days)} days")
            recent_days = None
        if recent_days is not None:
            values.append(int(recent_days))
    sql = (
        "SELECT tokens_input, tokens_output, points, "
        "COALESCE(tokens_input, 0) AS input_tokens "
        "FROM user_point_transaction WHERE "
        + " AND ".join(where)
        + " ORDER BY id DESC LIMIT ?"
    )
    values.append(int(limit))
    try:
        rows = conn.execute(sql, tuple(values)).fetchall()
    except sqlite3.OperationalError:
        return []
    samples: list[tuple[int, int, int, int]] = []
    for row in rows:
        samples.append(
            (
                _token_count(row["tokens_input"]),
                _token_count(row["tokens_output"]),
                0,
                _token_count(row["points"]),
            )
        )
    return samples


def estimate_run_points(
    user_id: int,
    surface: str,
    model_key: str,
    *,
    hint: Mapping[str, Any] | None = None,
) -> RunPointsEstimate:
    """只读预估：现价 × 历史 token p75 × 缓存折扣 × 安全系数，再夹地板。"""
    user_id = int(user_id)
    surface_key = str(surface or "aux").strip().lower() or "aux"
    model = str(model_key or "flash") or "flash"
    floor = _surface_floor(surface_key, hint)
    from .user_llm_keys import is_byok_model_key

    with get_conn() as conn:
        _ensure_account(conn, user_id)
        balance, reserved = _account_snapshot(conn, user_id)
        available = balance - reserved
        if is_byok_model_key(model):
            return RunPointsEstimate(
                points=0, input_tokens=0, output_tokens=0, cached_input_tokens=0,
                model_key=model, source=BYOK_ESTIMATE_SOURCE, sample_n=0,
                balance=balance, available=available, reserved=reserved, surface=surface_key,
            )
        user_samples = _history_token_samples(
            conn, user_id=user_id, surface=surface_key, limit=ESTIMATE_USER_SAMPLE_N
        )
        source = "floor"
        sample_n = 0
        samples = user_samples
        if len(user_samples) >= ESTIMATE_USER_MIN_SAMPLES:
            source = "user_p75"
            sample_n = len(user_samples)
        else:
            site_samples = _history_token_samples(
                conn,
                user_id=None,
                surface=surface_key,
                limit=ESTIMATE_USER_SAMPLE_N,
                recent_days=14,
            )
            if len(site_samples) >= ESTIMATE_USER_MIN_SAMPLES:
                samples = site_samples
                source = "site_p75"
                sample_n = len(site_samples)
            else:
                samples = []
        if samples:
            input_tokens = _p75([row[0] for row in samples])
            output_tokens = _p75([row[1] for row in samples])
            cached_tokens = _p75([row[2] for row in samples])
            billed = sum(row[3] for row in samples)
            # 与 _points_from_tokens 的 implied_per_1k 同一除数（历史参数名）。
            billable_units = sum(
                (
                    billable_input_tokens(row[0], row[2], _configured_cache_discount_percent())
                    + row[1]
                )
                / float(TOKENS_PER_PRICE_UNIT)
                for row in samples
            )
            implied = (billed / billable_units) if billable_units > 0 else 0.0
        else:
            input_tokens = output_tokens = cached_tokens = 0
            implied = 0.0
        raw = _points_from_tokens(
            conn,
            model,
            input_tokens,
            output_tokens,
            cached_tokens,
            implied_per_1k=implied,
        )
    estimate = max(floor, int(math.ceil(raw * estimate_safety())))
    result = RunPointsEstimate(
        points=estimate,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_input_tokens=cached_tokens,
        model_key=model,
        source=source,
        sample_n=sample_n,
        balance=balance,
        available=available,
        reserved=reserved,
        surface=surface_key,
    )
    logger.info(
        "points estimate user_id=%s surface=%s estimated_points=%s source=%s "
        "sample_n=%s balance=%s available=%s reserved=%s model=%s",
        user_id,
        surface_key,
        result.points,
        result.source,
        result.sample_n,
        result.balance,
        result.available,
        result.reserved,
        model,
    )
    return result


def _add_reserved(conn: sqlite3.Connection, user_id: int, points: int) -> None:
    if points <= 0 or not _has_reserved_column(conn):
        return
    conn.execute(
        "UPDATE user_point_account SET reserved = reserved + ?, "
        "updated_at = datetime('now') WHERE user_id = ?",
        (int(points), int(user_id)),
    )


def _sub_reserved(conn: sqlite3.Connection, user_id: int, points: int) -> None:
    if points <= 0 or not _has_reserved_column(conn):
        return
    conn.execute(
        "UPDATE user_point_account SET reserved = CASE "
        "WHEN reserved > ? THEN reserved - ? ELSE 0 END, "
        "updated_at = datetime('now') WHERE user_id = ?",
        (int(points), int(points), int(user_id)),
    )


def _ensure_points_for_run_locked(
    user_id: int,
    surface: str,
    model_key: str,
    *,
    hint: Mapping[str, Any] | None = None,
    reserve: bool = False,
    ref_id: str | None = None,
) -> RunPointsEstimate:
    """在已持有该 user 账户锁时跑完一次闸门事务。"""
    estimate = estimate_run_points(user_id, surface, model_key, hint=hint)
    if estimate.source == BYOK_ESTIMATE_SOURCE:
        return estimate
    ref = str(ref_id or "").strip()
    # 内存预留只在事务提交成功后写入。写在提交前的话，1213 回滚后重放会看见
    # 已有 ref 而跳过 _add_reserved，DB 里反而不再预留。
    reserved_points = 0
    should_publish = False
    with get_conn() as conn:
        _ensure_account(conn, user_id)
        _lock_account(conn, user_id)
        balance, reserved = _account_snapshot(conn, user_id)
        available = balance - reserved
        estimate = RunPointsEstimate(
            points=estimate.points,
            input_tokens=estimate.input_tokens,
            output_tokens=estimate.output_tokens,
            cached_input_tokens=estimate.cached_input_tokens,
            model_key=estimate.model_key,
            source=estimate.source,
            sample_n=estimate.sample_n,
            balance=balance,
            available=available,
            reserved=reserved,
            surface=estimate.surface,
        )
        if available <= 0 or available < estimate.points:
            raise InsufficientPointsError(
                format_insufficient_points_message(
                    estimate.points, balance, available
                ),
                estimate=estimate,
            )
        if reserve and ref:
            with _RESERVATIONS_LOCK:
                existing = _RESERVATIONS.get(ref)
            if existing is None:
                _add_reserved(conn, user_id, estimate.points)
                reserved_points = int(estimate.points)
                should_publish = True
    if should_publish and ref:
        with _RESERVATIONS_LOCK:
            _RESERVATIONS.setdefault(ref, (user_id, reserved_points))
    return estimate


def ensure_points_for_run(
    user_id: int,
    surface: str,
    model_key: str,
    *,
    hint: Mapping[str, Any] | None = None,
    reserve: bool = False,
    ref_id: str | None = None,
) -> RunPointsEstimate:
    """跑前闸门。available < estimate 或 available<=0 时抛 InsufficientPointsError。

    同一 user 在本进程内串行化。InnoDB 1213/1205 时整段重放（预估 + 加锁 + 预留），
    最多 3 次。预留在提交成功后才记入内存，重放不会叠第二次，也不会因为半笔内存
    记录跳过真正的预留。余额不足等其它错误不重试。
    """
    user_id = int(user_id)

    def attempt() -> RunPointsEstimate:
        with _user_account_lock(user_id):
            return _ensure_points_for_run_locked(
                user_id,
                surface,
                model_key,
                hint=hint,
                reserve=reserve,
                ref_id=ref_id,
            )

    return _retry_innodb_lock("ensure_points_for_run", user_id, attempt)


def release_run_reservation(ref_id: str | None) -> int:
    """终态释放预留，幂等。"""
    ref = str(ref_id or "").strip()
    if not ref:
        return 0
    with _RESERVATIONS_LOCK:
        pending = _RESERVATIONS.get(ref)
    if pending is None:
        return 0
    user_id = int(pending[0])
    with _user_account_lock(user_id):
        with _RESERVATIONS_LOCK:
            item = _RESERVATIONS.pop(ref, None)
        if item is None:
            return 0
        user_id, points = item
        try:
            with get_conn() as conn:
                _ensure_account(conn, user_id)
                _lock_account(conn, user_id)
                _sub_reserved(conn, user_id, points)
        except Exception:
            logger.exception("release reservation failed ref_id=%s", ref)
            with _RESERVATIONS_LOCK:
                _RESERVATIONS.setdefault(ref, (user_id, points))
            return 0
        return int(points)


def _release_reserved_locked(
    conn: sqlite3.Connection, ref_id: str | None
) -> int:
    ref = str(ref_id or "").strip()
    if not ref:
        return 0
    with _RESERVATIONS_LOCK:
        item = _RESERVATIONS.pop(ref, None)
    if item is None:
        return 0
    user_id, points = item
    _sub_reserved(conn, user_id, points)
    return int(points)


def reconcile_point_reservations() -> int:
    """Clear legacy process holds while preserving durable gateway exposure.

    Account locks precede current locking reads of attempt rows, matching the
    gateway order. Never use a pre-lock aggregate from a stale MySQL RR view.
    This remains startup-only for the single legacy worker; it is not a lease
    recovery mechanism for active legacy processes.
    """
    from .db import transaction_scope
    try:
        with transaction_scope() as conn:
            if not _has_reserved_column(conn):
                return 0
            from .db import _is_mysql_conn
            mysql = _is_mysql_conn(conn)
            def readable_table(table, columns):
                # information_schema hides tables the runtime cannot SELECT;
                # absence of metadata must never authorize releasing holds.
                try:
                    conn.execute("SELECT " + columns + " FROM " + table + " LIMIT 0")
                    return True
                except sqlite3.OperationalError as exc:
                    if mysql and exc.args and exc.args[0] == 1146:
                        return False
                    if not mysql and str(exc) == "no such table: " + table:
                        return False
                    raise
            has_attempts = readable_table("invstbot_model_attempt", "http_attempt_id,user_id,run_id,held_points,status")
            has_final_hold = readable_table("invstbot_model_root_hold", "run_id,user_id,held_points,required_points,status,prices_json,final_model_key")
            if has_attempts != has_final_hold:
                raise RuntimeError("Incomplete durable model reservation migration")
            if not has_attempts:
                cur = conn.execute("UPDATE user_point_account SET reserved = 0 WHERE reserved <> 0")
                cleared = max(0, int(getattr(cur, "rowcount", 0) or 0))
            else:
                suffix = " FOR UPDATE" if mysql else ""
                accounts = conn.execute("SELECT user_id FROM user_point_account WHERE reserved <> 0 "
                    "OR user_id IN (SELECT user_id FROM invstbot_model_attempt WHERE held_points > 0) "
                    "OR user_id IN (SELECT user_id FROM invstbot_model_root_hold WHERE held_points > 0) ORDER BY user_id").fetchall()
                cleared = 0
                for account in accounts:
                    uid = int(account["user_id"])
                    _lock_account(conn, uid)
                    rows = conn.execute("SELECT held_points FROM invstbot_model_attempt WHERE user_id=? AND held_points>0" + suffix, (uid,)).fetchall()
                    durable = sum(int(row["held_points"]) for row in rows)
                    final_rows = conn.execute("SELECT held_points FROM invstbot_model_root_hold WHERE user_id=? AND held_points>0" + suffix, (uid,)).fetchall()
                    durable += sum(int(row["held_points"]) for row in final_rows)
                    current = conn.execute("SELECT reserved FROM user_point_account WHERE user_id=?" + suffix, (uid,)).fetchone()
                    if int(current["reserved"]) != durable:
                        conn.execute("UPDATE user_point_account SET reserved=? WHERE user_id=?", (durable, uid))
                        cleared += 1
            if cleared:
                logger.warning("reconciled legacy point reservations; durable exposure retained accounts=%s", cleared)
        with _RESERVATIONS_LOCK:
            _RESERVATIONS.clear()
        return cleared
    except Exception as exc:  # noqa: BLE001 - startup must stay up
        logger.warning("reconcile point reservations skipped: %s", exc)
        return 0


def _overdraft_slack(estimate: int | None) -> int:
    est = max(0, int(estimate or 0))
    return max(overdraft_abs(), math.ceil(est * overdraft_ratio()))


def _record_remainder_pending(
    user_id: int, ref_id: str, remaining_points: int
) -> None:
    if remaining_points <= 0:
        return
    from .pending_charges import KIND_REMAINDER, record_pending_charge

    remainder_ref = f"{ref_id}:remainder"
    record_pending_charge(
        ref_id=remainder_ref,
        user_id=int(user_id),
        kind=KIND_REMAINDER,
        payload={
            "user_id": int(user_id),
            "remaining_points": int(remaining_points),
            "ref_id": remainder_ref,
            "original_ref_id": ref_id,
        },
    )


def consume_fixed_points(
    user_id: int,
    points: int,
    ref_id: str,
    *,
    note: str | None = None,
) -> int:
    """按固定点数入账（地板差额重放）；同一 ref_id 幂等。"""
    user_id = int(user_id)
    deduct = max(0, int(points))
    ref = str(ref_id).strip()
    if not ref:
        raise ValueError("consume_fixed_points 需要非空 ref_id")
    with _user_account_lock(user_id):
        with get_conn() as conn:
            _ensure_account(conn, user_id)
            _lock_account(conn, user_id)
            existing = conn.execute(
                "SELECT id FROM user_point_transaction "
                "WHERE user_id = ? AND type = 'consume' AND ref_id = ? LIMIT 1",
                (user_id, ref),
            ).fetchone()
            if existing is not None:
                return _balance_from_conn(conn, user_id)
            balance, reserved = _account_snapshot(conn, user_id)
            available = balance - reserved
            if deduct > available:
                raise InsufficientPointsError(
                    f"点数不足：需要 {deduct}，余额 {available}"
                )
            cur = conn.execute(
                "INSERT OR IGNORE INTO user_point_transaction "
                "(user_id, delta, type, points, ref_id, note) "
                "VALUES (?, ?, 'consume', ?, ?, ?)",
                (user_id, -deduct, deduct, ref, (note or "").strip() or None),
            )
            if cur.rowcount == 0:
                return _balance_from_conn(conn, user_id)
            if deduct:
                conn.execute(
                    "UPDATE user_point_account SET balance = balance - ?, "
                    "updated_at = datetime('now') WHERE user_id = ?",
                    (deduct, user_id),
                )
            return _balance_from_conn(conn, user_id)


def consume_points(
    user_id: int,
    model_key: str,
    input_tokens: int,
    output_tokens: int,
    ref_id: Optional[str],
    *,
    cached_input_tokens: int = 0,
    cache_discount_percent: int | None = None,
    allow_overdraft: bool = False,
    estimate: int | None = None,
    release_reserved_ref: str | None = None,
    note: str | None = None,
) -> int:
    """按模型价格扣点，并返回扣减后的账面余额。

    默认不允许负余额（aux / 单测契约）。chat/automation 主收尾传
    ``allow_overdraft=True``：落入 slack 且不低于 BALANCE_FLOOR 时全额入账，
    ``note='overdraft'``；超地板部分写入 pending 差额，不抛。
    """
    user_id = int(user_id)
    input_tokens = _token_count(input_tokens)
    output_tokens = _token_count(output_tokens)
    cached_input_tokens = min(input_tokens, _token_count(cached_input_tokens))
    discount = (
        _configured_cache_discount_percent()
        if cache_discount_percent is None
        else max(0, min(100, _token_count(cache_discount_percent)))
    )
    ref = str(ref_id).strip() if ref_id is not None else ""
    if not ref:
        raise ValueError("consume_points 需要非空 ref_id")

    remainder = 0
    with _user_account_lock(user_id):
        with get_conn() as conn:
            _ensure_account(conn, user_id)
            _lock_account(conn, user_id)
            _release_reserved_locked(conn, release_reserved_ref)
            existing = conn.execute(
                "SELECT id FROM user_point_transaction "
                "WHERE user_id = ? AND type = 'consume' AND ref_id = ? LIMIT 1",
                (user_id, ref),
            ).fetchone()
            if existing is not None:
                return _balance_from_conn(conn, user_id)

            price_input, price_output = _model_prices(conn, model_key)
            charged_input = billable_input_tokens(
                input_tokens,
                cached_input_tokens,
                discount,
            )
            points = _points_from_prices(
                charged_input, output_tokens, price_input, price_output
            )
            balance, reserved = _account_snapshot(conn, user_id)
            available = balance - reserved
            deduct = max(0, points)
            ledger_note = (note or "").strip() or None
            if deduct > available:
                if not allow_overdraft:
                    raise InsufficientPointsError(
                        f"点数不足：需要 {points}，余额 {available}"
                    )
                slack = _overdraft_slack(estimate)
                floor = balance_floor()
                over_by = deduct - available
                if over_by <= slack and (balance - deduct) >= floor:
                    ledger_note = ledger_note or "overdraft"
                else:
                    max_deduct = max(0, balance - floor)
                    remainder = max(0, deduct - max_deduct)
                    deduct = max_deduct
                    ledger_note = ledger_note or ("overdraft" if deduct else None)
            cur = conn.execute(
                "INSERT OR IGNORE INTO user_point_transaction "
                "(user_id, delta, type, model_key, tokens_input, tokens_output, "
                "points, ref_id, note) "
                "VALUES (?, ?, 'consume', ?, ?, ?, ?, ?, ?)",
                (
                    user_id,
                    -deduct,
                    str(model_key or "") or None,
                    input_tokens,
                    output_tokens,
                    deduct,
                    ref,
                    ledger_note,
                ),
            )
            if cur.rowcount == 0:
                return _balance_from_conn(conn, user_id)
            if deduct:
                conn.execute(
                    "UPDATE user_point_account SET balance = balance - ?, "
                    "updated_at = datetime('now') WHERE user_id = ?",
                    (deduct, user_id),
                )
            new_balance = _balance_from_conn(conn, user_id)
    if remainder:
        _record_remainder_pending(user_id, ref, remainder)
    return new_balance


def _grant_signup_with_conn(conn: sqlite3.Connection, user_id: int) -> int:
    user_id = int(user_id)
    _ensure_account(conn, user_id)
    _lock_account(conn, user_id)
    ref_id = f"signup:{user_id}"
    bonus = _signup_bonus_points()
    cur = conn.execute(
        "INSERT OR IGNORE INTO user_point_transaction "
        "(user_id, delta, type, points, ref_id, note) VALUES (?, ?, 'grant', ?, ?, ?)",
        (user_id, bonus, bonus, ref_id, "注册赠送"),
    )
    if cur.rowcount == 0:
        return _balance_from_conn(conn, user_id)
    conn.execute(
        "UPDATE user_point_account SET balance = balance + ?, total_granted = total_granted + ?, "
        "updated_at = datetime('now') WHERE user_id = ?",
        (bonus, bonus, user_id),
    )
    return _balance_from_conn(conn, user_id)


def grant_signup(user_id: int, conn: Optional[sqlite3.Connection] = None) -> int:
    """注册赠送点数；同一用户重复调用不会重复发放。"""
    if conn is not None:
        return _grant_signup_with_conn(conn, user_id)
    with get_conn() as own_conn:
        return _grant_signup_with_conn(own_conn, user_id)


def adjust_points(
    user_id: int,
    delta: int,
    note: Optional[str] = None,
    conn: Optional[sqlite3.Connection] = None,
) -> int:
    """管理员调点：正数还债/充值，负数不得把余额调到 0 以下。"""
    user_id = int(user_id)
    delta = int(delta)

    def apply(owned: sqlite3.Connection) -> int:
        _ensure_account(owned, user_id)
        _lock_account(owned, user_id)
        balance = _balance_from_conn(owned, user_id)
        if delta < 0 and balance + delta < 0:
            raise InsufficientPointBalanceError("点数调整后余额不能小于 0")
        owned.execute(
            "UPDATE user_point_account SET balance = balance + ?, "
            "total_granted = total_granted + ?, updated_at = datetime('now') "
            "WHERE user_id = ?",
            (delta, max(0, delta), user_id),
        )
        owned.execute(
            "INSERT INTO user_point_transaction "
            "(user_id, delta, type, note) VALUES (?, ?, 'admin_adjust', ?)",
            (user_id, delta, (note or "").strip() or None),
        )
        return _balance_from_conn(owned, user_id)

    if conn is not None:
        return apply(conn)
    with get_conn() as own_conn:
        return apply(own_conn)


def get_point_summary(conn: sqlite3.Connection, user_id: int) -> dict[str, int]:
    """在已有连接上读取管理员列表所需的余额摘要。"""
    balance, reserved = _account_snapshot(conn, int(user_id))
    row = conn.execute(
        "SELECT total_granted FROM user_point_account WHERE user_id = ?",
        (int(user_id),),
    ).fetchone()
    return {
        "balance": balance,
        "total_granted": int(row["total_granted"] or 0) if row is not None else 0,
        "reserved": reserved,
        "available": balance - reserved,
    }


def get_user_point_summary(conn: sqlite3.Connection, user_id: int) -> dict[str, int]:
    """读取个人中心点数汇总，不把其他用户流水混入统计。"""
    account = get_point_summary(conn, user_id)
    row = conn.execute(
        "SELECT "
        "COALESCE(SUM(CASE WHEN type = 'consume' THEN -delta ELSE 0 END), 0) "
        "AS total_consumed, "
        "COALESCE(SUM(CASE WHEN type IN ('grant', 'admin_adjust') AND delta > 0 "
        "THEN delta ELSE 0 END), 0) AS recharge_total "
        "FROM user_point_transaction WHERE user_id = ?",
        (int(user_id),),
    ).fetchone()
    return {
        **account,
        "total_consumed": int(row["total_consumed"] or 0) if row is not None else 0,
        "recharge_total": int(row["recharge_total"] or 0) if row is not None else 0,
    }
