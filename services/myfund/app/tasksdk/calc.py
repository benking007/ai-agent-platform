# -*- coding: utf-8 -*-
"""纯函数指标：不访问网络。"""

from __future__ import annotations

from collections.abc import Sequence


def _as_floats(values: Sequence[float | int | None]) -> list[float]:
    return [float(v) for v in values if v is not None]


def ma(values: Sequence[float | int | None], window: int) -> list[float | None]:
    """简单移动平均。前 ``window-1`` 个位置为 None。"""
    if window <= 0:
        raise ValueError("window must be > 0")
    nums = [None if v is None else float(v) for v in values]
    out: list[float | None] = []
    for i in range(len(nums)):
        if i + 1 < window:
            out.append(None)
            continue
        chunk = nums[i - window + 1 : i + 1]
        if any(x is None for x in chunk):
            out.append(None)
        else:
            out.append(sum(chunk) / window)  # type: ignore[arg-type]
    return out


def pct_change(
    values: Sequence[float | int | None], periods: int = 1
) -> list[float | None]:
    """百分比涨跌幅（小数，0.01 = 1%）。前 ``periods`` 个为 None。"""
    if periods <= 0:
        raise ValueError("periods must be > 0")
    nums = [None if v is None else float(v) for v in values]
    out: list[float | None] = []
    for i, v in enumerate(nums):
        if i < periods or v is None:
            out.append(None)
            continue
        prev = nums[i - periods]
        if prev is None or prev == 0:
            out.append(None)
            continue
        out.append((v - prev) / prev)
    return out


def volume_ratio(
    volumes: Sequence[float | int | None],
    window: int = 5,
) -> float | None:
    """最新成交量 / 此前 ``window`` 日均量。样本不足返回 None。"""
    if window <= 0:
        raise ValueError("window must be > 0")
    nums = _as_floats(volumes)
    if len(nums) < window + 1:
        return None
    latest = nums[-1]
    base = nums[-(window + 1) : -1]
    mean = sum(base) / len(base)
    if mean == 0:
        return None
    return latest / mean
