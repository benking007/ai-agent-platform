"""Evaluate the pure M1 research-mode router against labeled JSONL.

The checked-in corpus is an anonymized snapshot derived from recent production
``chat_job.prompt`` rows.  This script performs no database access and starts no
agents, so it is safe to rerun during tests and reviews.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.orchestration_core import evaluate_research_mode

DEFAULT_CORPUS = ROOT / "tests" / "fixtures" / "research_mode_shadow_corpus.jsonl"
MODES = ("single", "orchestrated")


def load_corpus(path: Path) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for line_no, raw in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        text = raw.strip()
        if not text:
            continue
        try:
            row = json.loads(text)
        except ValueError as exc:
            raise ValueError(f"{path}:{line_no}: invalid JSON") from exc
        if not isinstance(row, dict):
            raise TypeError(f"{path}:{line_no}: row must be an object")
        expected = row.get("expected_mode")
        if expected not in MODES:
            raise ValueError(f"{path}:{line_no}: invalid expected_mode={expected!r}")
        if not isinstance(row.get("request_text"), str):
            raise TypeError(f"{path}:{line_no}: request_text must be a string")
        rows.append(row)
    if len(rows) < 20:
        raise ValueError(f"labeled corpus requires at least 20 rows, got {len(rows)}")
    return rows


def _ratio(numerator: int, denominator: int) -> float:
    return round(numerator / denominator, 4) if denominator else 0.0


def evaluate_rows(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    confusion = {actual: {predicted: 0 for predicted in MODES} for actual in MODES}
    reason_counts: Counter[str] = Counter()
    recommendation_counts: Counter[str] = Counter()
    report_counts: Counter[str] = Counter()
    quick_total = 0
    quick_upgrades = 0
    deep_total = 0
    deep_detected = 0
    errors: list[dict[str, Any]] = []

    for row in rows:
        predicted, score, reasons = evaluate_research_mode(
            row["request_text"], row.get("symbols"), row.get("context")
        )
        expected = str(row["expected_mode"])
        confusion[expected][predicted] += 1
        recommendation_counts[predicted] += 1
        reason_counts.update(reasons)
        if row.get("report_requested"):
            report_counts[predicted] += 1
        if row.get("category") == "quick":
            quick_total += 1
            quick_upgrades += int(predicted == "orchestrated")
        if row.get("category") == "deep":
            deep_total += 1
            deep_detected += int(predicted == "orchestrated")
        if predicted != expected:
            errors.append(
                {
                    "sample_id": row.get("sample_id"),
                    "expected": expected,
                    "predicted": predicted,
                    "score": score,
                    "reasons": reasons,
                }
            )

    tp = confusion["orchestrated"]["orchestrated"]
    fp = confusion["single"]["orchestrated"]
    fn = confusion["orchestrated"]["single"]
    tn = confusion["single"]["single"]
    return {
        "samples": len(rows),
        "confusion_matrix": confusion,
        "metrics": {
            "orchestrated_precision": _ratio(tp, tp + fp),
            "orchestrated_recall": _ratio(tp, tp + fn),
            "quick_false_upgrade_rate": _ratio(quick_upgrades, quick_total),
            "deep_request_detection_rate": _ratio(deep_detected, deep_total),
            "accuracy": _ratio(tp + tn, len(rows)),
        },
        "counts": {
            "true_positive": tp,
            "false_positive": fp,
            "false_negative": fn,
            "true_negative": tn,
            "quick_samples": quick_total,
            "quick_false_upgrades": quick_upgrades,
            "deep_samples": deep_total,
            "deep_detected": deep_detected,
        },
        "recommendation_distribution": dict(sorted(recommendation_counts.items())),
        "report_recommendation_distribution": {
            mode: int(report_counts.get(mode, 0)) for mode in MODES
        },
        "reason_distribution": dict(reason_counts.most_common()),
        "misclassified": errors,
    }


def render_markdown(summary: dict[str, Any]) -> str:
    matrix = summary["confusion_matrix"]
    metrics = summary["metrics"]
    reports = summary["report_recommendation_distribution"]
    return "\n".join(
        [
            f"Samples: {summary['samples']}",
            "",
            "| actual \\ predicted | single | orchestrated |",
            "|---|---:|---:|",
            f"| single | {matrix['single']['single']} | {matrix['single']['orchestrated']} |",
            f"| orchestrated | {matrix['orchestrated']['single']} | {matrix['orchestrated']['orchestrated']} |",
            "",
            f"- orchestrated precision: {metrics['orchestrated_precision']:.2%}",
            f"- quick false-upgrade rate: {metrics['quick_false_upgrade_rate']:.2%}",
            f"- deep request detection rate: {metrics['deep_request_detection_rate']:.2%}",
            f"- report recommendations: single={reports['single']}, orchestrated={reports['orchestrated']}",
        ]
    )


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--input", type=Path, default=DEFAULT_CORPUS)
    parser.add_argument("--format", choices=("json", "markdown"), default="json")
    parser.add_argument("--fail-on-quick-upgrade", action="store_true")
    args = parser.parse_args(argv)
    summary = evaluate_rows(load_corpus(args.input))
    if args.format == "markdown":
        print(render_markdown(summary))
    else:
        print(json.dumps(summary, ensure_ascii=False, indent=2, sort_keys=True))
    if args.fail_on_quick_upgrade and summary["counts"]["quick_false_upgrades"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
