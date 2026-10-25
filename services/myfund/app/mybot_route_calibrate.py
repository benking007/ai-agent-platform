# -*- coding: utf-8 -*-
"""P3 校准 / release 管线：温度缩放 + 训练集导出，不在 CI 里训练新模型。"""
from __future__ import annotations

import json
import logging
import math
from typing import Any, Mapping, Sequence

from .db import _is_mysql_conn, get_conn, table_columns
from .mybot_decision import DecisionState, KeywordStubBackend
from .mybot_route_bank import load_published_route_bank
from .mybot_route_correction import (
    list_accepted_examples,
    mark_examples_used_in_train,
)
from .route_question_bank import BANK_VERSION, load_route_question_bank

logger = logging.getLogger(__name__)

# 样本过少时温度拟合没有意义；仍允许 --force 写下 gated release。
MIN_CALIBRATION_SAMPLES = 30
_TEMPERATURE_GRID = (
    0.50,
    0.75,
    1.00,
    1.25,
    1.50,
    1.75,
    2.00,
    2.50,
)

_SQLITE_RELEASE_DDL = """
CREATE TABLE IF NOT EXISTS route_model_release (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    bank_version    TEXT NOT NULL,
    backend         TEXT NOT NULL,
    checkpoint      TEXT,
    metrics_json    TEXT NOT NULL,
    active          INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_route_model_release_active
    ON route_model_release(active, id);
"""

_MYSQL_RELEASE_DDL = (
    "CREATE TABLE IF NOT EXISTS route_model_release ("
    "id BIGINT NOT NULL AUTO_INCREMENT, "
    "bank_version VARCHAR(32) NOT NULL, "
    "backend VARCHAR(32) NOT NULL, "
    "checkpoint VARCHAR(255) NULL, "
    "metrics_json TEXT NOT NULL, "
    "active TINYINT(1) NOT NULL DEFAULT 0, "
    "created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP, "
    "PRIMARY KEY (id), "
    "KEY idx_route_model_release_active (active, id)"
    ") ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci"
)


def ensure_route_model_release_schema(conn=None) -> None:
    def apply(owned) -> None:
        if table_columns(owned, "route_model_release"):
            return
        try:
            if _is_mysql_conn(owned):
                owned.execute(_MYSQL_RELEASE_DDL)
            else:
                owned.executescript(_SQLITE_RELEASE_DDL)
        except Exception as exc:  # noqa: BLE001 - 缺表则轻决策回退 stub
            logger.warning("route_model_release table unavailable: %s", exc)

    if conn is not None:
        apply(conn)
        return
    with get_conn() as owned:
        apply(owned)


def export_route_train_set(
    examples: Sequence[Mapping[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    rows = list(examples) if examples is not None else list_accepted_examples()
    exported: list[dict[str, Any]] = []
    for item in rows:
        text = str(item.get("text") or "").strip()
        gold = str(item.get("gold_route") or "").strip()
        if not text or not gold:
            continue
        exported.append(
            {
                "text": text,
                "gold_route": gold,
                "source": str(item.get("source") or ""),
                "id": item.get("id"),
            }
        )
    return exported


def compute_calibration_metrics(
    examples: Sequence[Mapping[str, Any]] | None = None,
    *,
    min_samples: int = MIN_CALIBRATION_SAMPLES,
) -> dict[str, Any]:
    """对已接受样例跑 stub，算准确率 / ECE / 温度。样本不足则 gated。"""
    rows = export_route_train_set(examples)
    bank = load_published_route_bank() or load_route_question_bank()
    engine = KeywordStubBackend()
    scored: list[tuple[dict[str, float], str, str]] = []
    for item in rows:
        result = engine.decide(
            DecisionState(text=str(item["text"])),
            bank["questions"],
        )
        route = result.answers.get("route") or {}
        probs = route.get("probabilities") if isinstance(route, Mapping) else None
        if not isinstance(probs, Mapping) or not probs:
            continue
        scored.append(
            (
                {str(key): float(value) for key, value in probs.items()},
                str(result.destination),
                str(item["gold_route"]),
            )
        )
    n_total = len(rows)
    n_scored = len(scored)
    gated = n_scored < int(min_samples)
    accuracy = (
        sum(1 for _probs, pred, gold in scored if pred == gold) / n_scored
        if n_scored
        else 0.0
    )
    ece = _expected_calibration_error(scored)
    temperature = 1.0 if gated else _fit_temperature(scored)
    return {
        "n_examples": n_total,
        "n_scored": n_scored,
        "min_samples": int(min_samples),
        "gated": gated,
        "accuracy": round(accuracy, 6),
        "ece": round(ece, 6),
        "temperature": round(temperature, 4),
        "backend": "temperature" if not gated else "keyword_stub",
        "bank_version": str(bank.get("version") or BANK_VERSION),
    }


def persist_route_model_release(
    *,
    bank_version: str,
    backend: str,
    metrics: Mapping[str, Any],
    checkpoint: str | None = None,
    active: bool = False,
) -> dict[str, Any]:
    payload = json.dumps(dict(metrics), ensure_ascii=False)
    with get_conn() as conn:
        ensure_route_model_release_schema(conn)
        if not table_columns(conn, "route_model_release"):
            raise RuntimeError("route_model_release table unavailable")
        cur = conn.execute(
            "INSERT INTO route_model_release "
            "(bank_version, backend, checkpoint, metrics_json, active) "
            "VALUES (?, ?, ?, ?, ?)",
            (
                str(bank_version),
                str(backend),
                checkpoint,
                payload,
                1 if active else 0,
            ),
        )
        release_id = int(cur.lastrowid) if cur.lastrowid else None
    if release_id is None:
        raise RuntimeError("route_model_release insert returned no id")
    if active:
        activate_route_model_release(release_id)
    loaded = get_route_model_release(release_id)
    if loaded is None:
        raise RuntimeError("route_model_release missing after insert")
    return loaded


def activate_route_model_release(release_id: int) -> dict[str, Any] | None:
    current = get_route_model_release(release_id)
    if current is None:
        return None
    with get_conn() as conn:
        conn.execute("UPDATE route_model_release SET active = 0 WHERE active = 1")
        conn.execute(
            "UPDATE route_model_release SET active = 1 WHERE id = ?",
            (int(release_id),),
        )
    return get_route_model_release(release_id)


def get_route_model_release(release_id: int) -> dict[str, Any] | None:
    with get_conn() as conn:
        if not table_columns(conn, "route_model_release"):
            return None
        row = conn.execute(
            "SELECT id, bank_version, backend, checkpoint, metrics_json, "
            "active, created_at FROM route_model_release WHERE id = ?",
            (int(release_id),),
        ).fetchone()
    if row is None:
        return None
    return _row_to_release(row)


def list_route_model_releases(*, limit: int = 50) -> dict[str, Any]:
    cap = max(1, min(int(limit), 200))
    with get_conn() as conn:
        ensure_route_model_release_schema(conn)
        if not table_columns(conn, "route_model_release"):
            return {"items": []}
        rows = conn.execute(
            "SELECT id, bank_version, backend, checkpoint, metrics_json, "
            "active, created_at FROM route_model_release "
            "ORDER BY id DESC LIMIT ?",
            (cap,),
        ).fetchall()
    return {"items": [_row_to_release(row) for row in rows]}


def load_active_route_model_release() -> dict[str, Any] | None:
    with get_conn() as conn:
        if not table_columns(conn, "route_model_release"):
            return None
        row = conn.execute(
            "SELECT id, bank_version, backend, checkpoint, metrics_json, "
            "active, created_at FROM route_model_release "
            "WHERE active = 1 ORDER BY id DESC LIMIT 1"
        ).fetchone()
    if row is None:
        return None
    return _row_to_release(row)


def calibrate_and_release(
    *,
    min_samples: int = MIN_CALIBRATION_SAMPLES,
    force: bool = False,
    activate: bool = False,
    mark_used: bool = False,
) -> dict[str, Any]:
    """读取 accepted 样例，写一条 route_model_release。样本不足默认不激活。"""
    examples = list_accepted_examples()
    metrics = compute_calibration_metrics(examples, min_samples=min_samples)
    gated = bool(metrics.get("gated"))
    if gated and not force:
        return {
            "ok": False,
            "gated": True,
            "release": None,
            "metrics": metrics,
            "reason": (
                f"need at least {min_samples} scored accepted examples; "
                f"got {metrics.get('n_scored', 0)}"
            ),
        }
    backend = "temperature" if (force or not gated) else "keyword_stub"
    if gated:
        backend = "keyword_stub"
        activate = False
    release = persist_route_model_release(
        bank_version=str(metrics.get("bank_version") or BANK_VERSION),
        backend=backend,
        metrics=metrics,
        checkpoint=None,
        active=activate and not gated,
    )
    if mark_used and not gated:
        ids = [int(item["id"]) for item in examples if item.get("id") is not None]
        mark_examples_used_in_train(ids)
    return {"ok": True, "gated": gated, "release": release, "metrics": metrics}


def _row_to_release(row) -> dict[str, Any]:
    try:
        metrics = json.loads(row["metrics_json"] or "{}")
    except (TypeError, ValueError, json.JSONDecodeError):
        metrics = {}
    return {
        "id": int(row["id"]),
        "bank_version": str(row["bank_version"] or ""),
        "backend": str(row["backend"] or ""),
        "checkpoint": str(row["checkpoint"] or "") or None,
        "metrics": metrics,
        "active": bool(int(row["active"] or 0)),
        "created_at": str(row["created_at"] or ""),
    }


def _expected_calibration_error(
    scored: Sequence[tuple[dict[str, float], str, str]],
    *,
    bins: int = 5,
) -> float:
    if not scored:
        return 0.0
    buckets: list[list[tuple[float, int]]] = [[] for _ in range(bins)]
    for probs, pred, gold in scored:
        confidence = float(probs.get(pred, 0.0))
        index = min(bins - 1, max(0, int(confidence * bins)))
        buckets[index].append((confidence, 1 if pred == gold else 0))
    total = len(scored)
    ece = 0.0
    for bucket in buckets:
        if not bucket:
            continue
        acc = sum(hit for _conf, hit in bucket) / len(bucket)
        conf = sum(conf for conf, _hit in bucket) / len(bucket)
        ece += (len(bucket) / total) * abs(acc - conf)
    return ece


def _fit_temperature(
    scored: Sequence[tuple[dict[str, float], str, str]],
) -> float:
    if not scored:
        return 1.0
    best_t = 1.0
    best_nll = float("inf")
    for temperature in _TEMPERATURE_GRID:
        nll = 0.0
        for probs, _pred, gold in scored:
            scaled = _softmax_temp(probs, temperature)
            nll -= math.log(max(scaled.get(gold, 1e-9), 1e-9))
        if nll < best_nll:
            best_nll = nll
            best_t = temperature
    return best_t


def _softmax_temp(probs: Mapping[str, float], temperature: float) -> dict[str, float]:
    keys = list(probs)
    logits = [
        math.log(max(float(probs[key]), 1e-9)) / max(float(temperature), 0.05)
        for key in keys
    ]
    peak = max(logits) if logits else 0.0
    exps = [math.exp(item - peak) for item in logits]
    total = sum(exps) or 1.0
    return {key: exps[index] / total for index, key in enumerate(keys)}
