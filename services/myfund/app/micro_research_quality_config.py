"""Administrator policy for screenshot review, frozen per coding run."""
from __future__ import annotations

import json
import logging

from .db import get_conn, transaction_scope
from .time_semantics import format_utc_storage

logger = logging.getLogger(__name__)
QUALITY_KEY = "micro_research_quality_config"
VISION_MODES = ("off", "advisory", "required")
DEFAULT_QUALITY = {"vision_mode": "advisory"}


def validate_quality(payload):
    if (not isinstance(payload, dict) or set(payload) != {"vision_mode"} or type(payload["vision_mode"]) is not str
            or payload["vision_mode"] not in VISION_MODES):
        raise ValueError("请选择关闭、建议性评审或必须通过视觉评审")
    return {"vision_mode": payload["vision_mode"]}


def get_micro_research_quality_document():
    try:
        with get_conn() as conn:
            row = conn.execute("SELECT v,updated_at FROM app_settings WHERE k=?", (QUALITY_KEY,)).fetchone()
        if row is not None:
            raw = json.loads(row["v"])
            if (not isinstance(raw, dict) or set(raw) != {"config", "updated_by"}
                    or type(raw["updated_by"]) is not int):
                raise ValueError("invalid_quality_document")
            policy = validate_quality(raw["config"])
            return {"config": policy, "defaults": dict(DEFAULT_QUALITY), "updated_by": raw.get("updated_by"),
                    "updated_at": row["updated_at"], "source": "db", "effect": "next_micro_research_run"}
    except Exception:
        logger.warning("micro research quality settings unavailable; using defaults")
    return {"config": dict(DEFAULT_QUALITY), "defaults": dict(DEFAULT_QUALITY), "updated_by": None,
            "updated_at": None, "source": "default", "effect": "next_micro_research_run"}


def get_micro_research_quality():
    return get_micro_research_quality_document()["config"]


def save_micro_research_quality(payload, *, updated_by: int):
    policy = validate_quality(payload)
    if type(updated_by) is not int:
        raise TypeError("invalid administrator")
    from .maintenance import ensure_app_settings_table
    with get_conn() as conn:
        ensure_app_settings_table(conn)
    now = format_utc_storage()
    with transaction_scope() as conn:
        encoded = json.dumps({"config": policy, "updated_by": updated_by}, ensure_ascii=False)
        conn.execute("INSERT INTO app_settings(k,v,updated_at) VALUES(?,?,?) "
                     "ON CONFLICT(k) DO UPDATE SET v=excluded.v,updated_at=excluded.updated_at",
                     (QUALITY_KEY, encoded, now))
    return {"config": policy, "defaults": dict(DEFAULT_QUALITY), "updated_by": updated_by,
            "updated_at": now, "source": "db", "effect": "next_micro_research_run"}
