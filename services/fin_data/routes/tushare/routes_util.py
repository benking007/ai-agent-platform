# -*- coding: utf-8 -*-
"""Shared helpers for tushare_*_routes.py modules.

Three small primitives extracted so every Tushare route layer behaves the
same way around DataFrame serialisation, kwarg cleanup, and error format:

* :func:`df_to_records` — pandas.DataFrame / list → JSON-safe rows (NaN→None)
* :func:`scrub_nan`     — in-place NaN→None on a list of dicts
* :func:`err`           — uniform 503 (default) error response
* :func:`call`          — pool.call wrapper that drops empty kwargs
"""
from __future__ import annotations

import math
from typing import Any

from fastapi.responses import JSONResponse

import clients.tushare_client_pool as _pool

TushareSkillUnavailable = _pool.TushareSkillUnavailable


def scrub_nan(rows: list[dict]) -> list[dict]:
    for r in rows:
        for k, v in list(r.items()):
            if isinstance(v, float) and math.isnan(v):
                r[k] = None
    return rows


def df_to_records(df: Any) -> list[dict]:
    """Convert tushare result to JSON-safe list-of-dict.

    Handles pandas.DataFrame (real upstream) and plain lists (test fakes).
    Both branches scrub NaN since FastAPI's JSON encoder rejects NaN.
    """
    if df is None:
        return []
    if isinstance(df, list):
        return scrub_nan(df)
    if hasattr(df, "to_dict"):
        return scrub_nan(df.to_dict(orient="records"))
    return list(df)


def err(msg: str, status: int = 503) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": msg})


def call(api_name: str, **kwargs: Any) -> Any:
    """Pool.call shim that drops None / empty-string kwargs so we never
    forward empty filters that Tushare might interpret literally."""
    clean = {k: v for k, v in kwargs.items() if v is not None and v != ""}
    return _pool.call(api_name, **clean)
