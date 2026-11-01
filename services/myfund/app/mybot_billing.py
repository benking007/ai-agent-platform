# -*- coding: utf-8 -*-
"""MyBot L1 本地 LLM 回合积分：与 ExpertCall 同一套 ensure / consume。"""
from __future__ import annotations

import logging
from typing import Any

from .points import (
    InsufficientPointsError,
    consume_points,
    ensure_points_for_run,
    estimate_usage_tokens_with_cache,
)

logger = logging.getLogger(__name__)

MYBOT_LOCAL_SURFACE = "mybot_local"


def billing_ref_id(run_id: int) -> str:
    return f"mybot-run:{int(run_id)}"


def gate_local_turn(
    user_id: int,
    model_key: str,
    run_id: int | None,
) -> None:
    """跑前预估闸门。无 run_id 时跳过（单测直调 execute_local_turn 的常见路径）。"""
    if run_id is None:
        return
    ensure_points_for_run(
        int(user_id),
        MYBOT_LOCAL_SURFACE,
        str(model_key or "auto"),
        reserve=False,
        ref_id=billing_ref_id(int(run_id)),
    )


def charge_local_turn(
    user_id: int,
    model_key: str,
    result: Any,
    run_id: int | None,
    *,
    prompt: str = "",
) -> bool:
    """按真实 usage 扣点；同一 run_id 幂等。无 usage 时不写流水。"""
    if run_id is None:
        return False
    usage = getattr(result, "usage", None) or {}
    answer_text = str(getattr(result, "answer", "") or "")
    input_tokens, output_tokens, cached = estimate_usage_tokens_with_cache(
        usage, prompt, answer_text
    )
    if input_tokens <= 0 and output_tokens <= 0:
        return False
    ref = billing_ref_id(int(run_id))
    try:
        consume_points(
            int(user_id),
            str(model_key or "auto"),
            input_tokens,
            output_tokens,
            ref_id=ref,
            cached_input_tokens=cached,
            allow_overdraft=True,
        )
    except InsufficientPointsError as exc:
        logger.warning(
            "mybot local consume skipped run_id=%s user_id=%s: %s",
            run_id,
            user_id,
            exc,
        )
        return False
    return True
