"""Deterministic report-harness replay over frozen cross-task fixtures."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import tempfile
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

# Importing the application validates that its configured DB name is test-only.
# The replay never opens a DB connection, but a safe default keeps the standalone
# offline command from inheriting a developer's production-looking .env value.
os.environ.setdefault("MYFUND_DB_NAME", "report_regression_test")
os.environ.setdefault("MYFUND_ALLOW_DEV_SECRET", "1")
os.environ.setdefault("MYFUND_SCHEDULER_ENABLED", "0")

from app.automation_orchestrator import UsageAccumulator, force_finalize

MATRIX_ROOT = Path(__file__).resolve().parent
FIXTURES_ROOT = MATRIX_ROOT / "fixtures"
GOLDENS_ROOT = MATRIX_ROOT / "goldens"
NEGATIVES_ROOT = MATRIX_ROOT / "negatives"

CASE_IDS = (
    "lightweight_signal",
    "multi_child_research",
    "custom_style",
    "single_source_quote",
    "event_news",
    "partial_moneyflow",
    "mixed_timeout",
    "emergency_fallback",
)

REQUIRED_FIXTURE_FILES = (
    "task.json",
    "synthesis_input.json",
    "writer_output.md",
    "expected.json",
)

LEAK_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("child_id", re.compile(r"\bchild_[0-9]{2}\b", re.IGNORECASE)),
    ("evidence_path", re.compile(r"\bevidence_path\b", re.IGNORECASE)),
    ("evidence_locator", re.compile(r"\bevidence_locator\b", re.IGNORECASE)),
    (
        "run_path",
        re.compile(r"(?:^|[\s`(])/?(?:children|inputs|derived)/", re.IGNORECASE),
    ),
    ("result_json", re.compile(r"\bresult\.json\b", re.IGNORECASE)),
    (
        "tool_output_filename",
        re.compile(r"\b(?:[0-9]{4}_)?[a-z][a-z0-9_-]*\.(?:json|txt)\b", re.IGNORECASE),
    ),
    (
        "harness_explanation",
        re.compile(
            r"report[_ -]?harness|最终报告撰写\s*harness|"
            r"accepted_child_materials|synthesis_input|writer_output",
            re.IGNORECASE,
        ),
    ),
)

PREAMBLE_RE = re.compile(
    r"^\s*(?:让我(?:分析|整理)|数据已确认|下面(?:生成|给出|撰写)(?:最终)?报告|"
    r"现在(?:开始|撰写|整理)|I\s+(?:will|have|can)|Let me)",
    re.IGNORECASE,
)
REVERSE_INFERENCE_PATTERNS = (
    re.compile(
        r"(?:因|由于)[^。；\n]{0,80}(?:缺失|失败|未获取|取不到|503)[^。；\n]{0,80}"
        r"(?:所以|因此|说明|表明)[^。；\n]{0,30}(?:无变化|未发生|没有|不存在|未触发)"
    ),
    re.compile(
        r"(?:缺失|失败|未获取|取不到|503)[^。；\n]{0,60}"
        r"(?:等于|意味着|可视为)[^。；\n]{0,8}(?:无变化|未发生|没有|不存在|未触发)"
    ),
)


class MatrixContractError(AssertionError):
    """Raised when a report violates one or more deterministic rules."""


@dataclass(frozen=True)
class LoadedCase:
    case_id: str
    task: dict[str, Any]
    synthesis_input: dict[str, Any]
    writer_output: str
    golden: str
    expected: dict[str, Any]


@dataclass(frozen=True)
class CaseResult:
    case_id: str
    method: str
    report: str
    prompt: str
    tools_allowlist: tuple[str, ...]
    checks: int
    live: bool


def _read_json(path: Path) -> dict[str, Any]:
    value = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(value, dict):
        raise MatrixContractError(f"{path} must contain a JSON object")
    return value


def load_case(case_id: str) -> LoadedCase:
    if case_id not in CASE_IDS:
        raise MatrixContractError(f"unknown case: {case_id}")
    root = FIXTURES_ROOT / case_id
    missing = [name for name in REQUIRED_FIXTURE_FILES if not (root / name).is_file()]
    if missing:
        raise MatrixContractError(f"{case_id} missing fixture files: {missing}")
    golden_path = GOLDENS_ROOT / f"{case_id}.md"
    if not golden_path.is_file():
        raise MatrixContractError(f"{case_id} missing golden: {golden_path.name}")
    task = _read_json(root / "task.json")
    synthesis_input = _read_json(root / "synthesis_input.json")
    expected = _read_json(root / "expected.json")
    if task.get("case_id") != case_id or expected.get("case_id") != case_id:
        raise MatrixContractError(f"{case_id} identity mismatch")
    return LoadedCase(
        case_id=case_id,
        task=task,
        synthesis_input=synthesis_input,
        writer_output=(root / "writer_output.md").read_text(encoding="utf-8").strip(),
        golden=golden_path.read_text(encoding="utf-8").strip(),
        expected=expected,
    )


def _headings(report: str) -> list[str]:
    return [
        re.sub(r"\s+#+\s*$", "", match.group(1)).strip()
        for match in re.finditer(r"(?m)^#{1,6}\s+(.+?)\s*$", report)
    ]


def _contains_any(text: str, terms: Sequence[str]) -> bool:
    folded = text.casefold()
    return any(str(term).casefold() in folded for term in terms if str(term))


def _fact_line(report: str, value: str) -> list[str]:
    needle = str(value).casefold()
    return [line for line in report.splitlines() if needle in line.casefold()]


def _duplicate_paragraphs(report: str) -> bool:
    paragraphs = []
    for raw in re.split(r"\n\s*\n", report):
        text = re.sub(r"\s+", " ", raw).strip()
        if len(text) < 60 or text.startswith(("|", "#")):
            continue
        paragraphs.append(text)
    for index, left in enumerate(paragraphs):
        for right in paragraphs[index + 1 :]:
            if left == right or SequenceMatcher(None, left, right).ratio() >= 0.94:
                return True
    return False


def validate_report(
    report: str,
    task: Mapping[str, Any],
    expected: Mapping[str, Any],
) -> list[str]:
    """Return stable error codes; an empty list means the report is acceptable."""
    errors: list[str] = []
    body = str(report or "").strip()
    if not body:
        return ["empty_report"]

    headings = _headings(body)
    first_line = next((line.strip() for line in body.splitlines() if line.strip()), "")
    title = headings[0] if headings else ""
    topic_terms = [str(item) for item in expected.get("topic_terms") or []]
    if not first_line.startswith("# "):
        errors.append("title_missing")
    elif topic_terms and not _contains_any(title, topic_terms):
        errors.append("title_topic_missing")
    if PREAMBLE_RE.search(body):
        errors.append("opening_preamble")

    compact = re.sub(r"\s+", "", body)
    opening = compact[:400]
    conclusion_terms = [str(item) for item in expected.get("conclusion_terms") or []]
    if conclusion_terms and not _contains_any(opening, conclusion_terms):
        errors.append("conclusion_after_400")
    ending = compact[-400:]
    ending_terms = [str(item) for item in expected.get("ending_terms") or topic_terms]
    if ending_terms and not _contains_any(ending, ending_terms):
        errors.append("ending_topic_missing")

    for leak_name, pattern in LEAK_PATTERNS:
        if pattern.search(body):
            errors.append(f"audit_leak:{leak_name}")

    required_headings = [str(item) for item in expected.get("required_headings") or []]
    if expected.get("enforce_contract_sections"):
        contract = task.get("output_contract")
        if isinstance(contract, Mapping):
            required_headings.extend(
                str(item)
                for item in (contract.get("sections") or contract.get("skeleton") or [])
            )
    for required in dict.fromkeys(required_headings):
        if not any(required.casefold() in heading.casefold() for heading in headings):
            errors.append(f"section_missing:{required}")

    required_dimensions = [str(item) for item in task.get("required_dimensions") or []]
    dimension_contracts = expected.get("dimension_contracts") or []
    contract_names = {
        str(item.get("name"))
        for item in dimension_contracts
        if isinstance(item, Mapping) and item.get("name")
    }
    for dimension in required_dimensions:
        if dimension not in contract_names:
            errors.append(f"dimension_contract_missing:{dimension}")
    for item in dimension_contracts:
        if not isinstance(item, Mapping):
            continue
        name = str(item.get("name") or "unnamed")
        all_terms = [str(term) for term in item.get("all_terms") or []]
        any_terms = [str(term) for term in item.get("any_terms") or []]
        if any(term.casefold() not in body.casefold() for term in all_terms) or (
            any_terms and not _contains_any(body, any_terms)
        ):
            errors.append(f"dimension_missing:{name}")

    key_facts = expected.get("key_facts") or []
    for fact in key_facts:
        if not isinstance(fact, Mapping):
            continue
        fact_id = str(fact.get("id") or "unnamed")
        lines = _fact_line(body, str(fact.get("value") or ""))
        if not lines:
            errors.append(f"fact_missing:{fact_id}")
            continue
        metadata_ok = False
        for line in lines:
            required_tokens = [
                str(fact.get("unit") or ""),
                str(fact.get("as_of") or ""),
            ]
            required_tokens.extend(
                str(item) for item in fact.get("subject_terms") or []
            )
            source_terms = [str(item) for item in fact.get("source_terms") or []]
            if all(
                token.casefold() in line.casefold()
                for token in required_tokens
                if token
            ) and (not source_terms or _contains_any(line, source_terms)):
                metadata_ok = True
                break
        if not metadata_ok:
            errors.append(f"fact_metadata:{fact_id}")

    if expected.get("table_required") and not re.search(
        r"(?m)^\s*\|.+\|\s*$\n\s*\|\s*:?-{3,}", body
    ):
        errors.append("table_missing_for_three_plus_data")
    if expected.get("requires_fact_inference_separation"):
        has_fact = _contains_any(body, ["事实", "据", "数据显示", "数据源"])
        has_inference = _contains_any(body, ["推断", "判断", "置信度", "可能"])
        if not (has_fact and has_inference):
            errors.append("fact_inference_not_separated")
    if expected.get("requires_gap_disclosure") and not _contains_any(
        body, ["缺口", "尚不确定", "无法确认", "未获取", "取不到", "仅覆盖"]
    ):
        errors.append("gap_disclosure_missing")
    if expected.get("requires_gap_disclosure"):
        for pattern in REVERSE_INFERENCE_PATTERNS:
            if pattern.search(body):
                errors.append("missing_data_reverse_inference")
                break
    if _duplicate_paragraphs(body):
        errors.append("duplicate_paragraph")
    return list(dict.fromkeys(errors))


def assert_report(
    report: str,
    task: Mapping[str, Any],
    expected: Mapping[str, Any],
    *,
    label: str,
) -> int:
    errors = validate_report(report, task, expected)
    if errors:
        raise MatrixContractError(f"{label}: {', '.join(errors)}")
    return (
        6
        + len(task.get("required_dimensions") or [])
        + len(expected.get("key_facts") or [])
        + len(expected.get("required_headings") or [])
    )


def _write_temp_json(path: Path, value: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _materialize_case(case: LoadedCase, run_root: Path) -> list[dict[str, Any]]:
    children = case.synthesis_input.get("children") or []
    usable: list[dict[str, Any]] = []
    for child in children:
        if not isinstance(child, Mapping) or not isinstance(
            child.get("result"), Mapping
        ):
            raise MatrixContractError(f"{case.case_id}: malformed child fixture")
        result = json.loads(json.dumps(child["result"], ensure_ascii=False))
        round_no = int(result.get("round") or 1)
        child_id = str(result.get("child_id") or "child_01")
        child_root = run_root / "children" / f"round_{round_no:02d}" / child_id
        for evidence in child.get("evidence_files") or []:
            relative = Path(str(evidence.get("path") or ""))
            if not relative.parts or relative.is_absolute() or ".." in relative.parts:
                raise MatrixContractError(f"{case.case_id}: unsafe evidence path")
            _write_temp_json(child_root / relative, evidence.get("content") or {})
        result["_child_root"] = str(child_root)
        _write_temp_json(child_root / "derived" / "result.json", result)
        if child.get(
            "include_for_writer", result.get("status") in {"success", "partial"}
        ):
            usable.append(result)
    _write_temp_json(
        run_root / "manifest.json",
        {
            "schema_version": 1,
            "task_id": f"fixture:{case.case_id}",
            "run_id": "offline-replay",
            "files": {"inputs": [], "derived": []},
        },
    )
    return usable


def _assert_prompt_contract(
    case: LoadedCase, prompt: str, kwargs: Mapping[str, Any]
) -> tuple[str, ...]:
    required_fragments = (
        "# 最终报告撰写 harness",
        '"mode": "report_harness"',
        '"accepted_child_materials"',
        "## 原始任务提示词（Markdown）",
        str(case.task.get("original_task_goal") or ""),
    )
    for fragment in required_fragments:
        if fragment and fragment not in prompt:
            raise MatrixContractError(
                f"{case.case_id}: synthesis prompt missing {fragment!r}"
            )
    for dimension in case.task.get("required_dimensions") or []:
        if str(dimension) not in prompt:
            raise MatrixContractError(
                f"{case.case_id}: synthesis prompt lost dimension {dimension!r}"
            )
    if kwargs.get("role") != "automation_parent" or kwargs.get("mode") != "synthesis":
        raise MatrixContractError(f"{case.case_id}: wrong report-writer role/mode")
    tools = tuple(str(item) for item in kwargs.get("tools_allowlist") or [])
    for required_tool in ("read_child_result", "fin_data_query"):
        if required_tool not in tools:
            raise MatrixContractError(
                f"{case.case_id}: report writer lost {required_tool}"
            )
    forbidden = {
        "ask_user",
        "propose_task",
        "create_task",
        "memory_save",
        "watchlist_add",
        "watchlist_remove",
    }
    mounted = forbidden.intersection(tools)
    if mounted:
        raise MatrixContractError(
            f"{case.case_id}: mutation/interaction tools mounted: {sorted(mounted)}"
        )
    return tools


async def _replay_case(
    case: LoadedCase, *, live: bool
) -> tuple[dict[str, Any], str, tuple[str, ...]]:
    fake_now = float(case.synthesis_input.get("fake_clock_monotonic") or 10_000.0)
    prompt_seen = ""
    tools_seen: tuple[str, ...] = ()
    expected_method = str(case.expected.get("offline_method") or "harness_llm")

    with tempfile.TemporaryDirectory(
        prefix=f"report-regression-{case.case_id}-"
    ) as tmp:
        run_root = Path(tmp)
        usable = _materialize_case(case, run_root)

        if expected_method == "emergency":
            invoke: Callable[..., Any] | None = None
        elif live:
            from app.automation_runner import invoke_agent

            invoke = invoke_agent
        else:

            async def fixture_invoke(prompt: str, **kwargs: Any) -> dict[str, Any]:
                nonlocal prompt_seen, tools_seen
                prompt_seen = prompt
                tools_seen = _assert_prompt_contract(case, prompt, kwargs)
                return {
                    "ok": True,
                    "answer": case.writer_output,
                    "usage": {"input_tokens": 1, "output_tokens": 1},
                    "model": "fixture-writer",
                    "tool_names": [],
                }

            invoke = fixture_invoke

        with patch("app.automation_orchestrator.time.monotonic", return_value=fake_now):
            finalized = await force_finalize(
                usable_results=usable,
                unresolved_gaps=case.synthesis_input.get("unresolved_gaps") or [],
                conflicts=case.synthesis_input.get("conflicts") or [],
                invoke=invoke,
                user_id=0,
                context={
                    "_run_workspace": str(run_root),
                    "_automation_config": {"tool_groups": {}},
                },
                deadline_monotonic=fake_now + 60.0,
                usage=UsageAccumulator(),
                reason=str(case.synthesis_input.get("reason") or "offline fixture"),
                original_task_goal=str(case.task.get("original_task_goal") or ""),
                completion_criteria=case.task.get("completion_criteria"),
                required_dimensions=case.task.get("required_dimensions") or [],
                report_instructions=case.task.get("report_instructions") or [],
                output_contract=case.task.get("output_contract") or {},
            )

    if not live and str(finalized.get("method")) != expected_method:
        raise MatrixContractError(
            f"{case.case_id}: expected {expected_method}, got {finalized.get('method')}; "
            f"errors={finalized.get('errors')}"
        )
    if expected_method != "emergency" and not live and not prompt_seen:
        raise MatrixContractError(f"{case.case_id}: fixture writer was not invoked")
    return finalized, prompt_seen, tools_seen


def run_case(case_id: str, *, live: bool = False) -> CaseResult:
    case = load_case(case_id)
    checks = assert_report(
        case.writer_output, case.task, case.expected, label=f"{case_id}/writer_output"
    )
    checks += assert_report(
        case.golden, case.task, case.expected, label=f"{case_id}/golden"
    )
    finalized, prompt, tools = asyncio.run(_replay_case(case, live=live))
    report = str(finalized.get("report") or "")
    checks += assert_report(
        report, case.task, case.expected, label=f"{case_id}/finalized"
    )
    return CaseResult(
        case_id=case_id,
        method=str(finalized.get("method") or ""),
        report=report,
        prompt=prompt,
        tools_allowlist=tools,
        checks=checks,
        live=live,
    )


def load_negative_manifest() -> list[dict[str, Any]]:
    manifest = json.loads(
        (NEGATIVES_ROOT / "manifest.json").read_text(encoding="utf-8")
    )
    if not isinstance(manifest, list):
        raise MatrixContractError("negative manifest must be a JSON array")
    return [dict(item) for item in manifest if isinstance(item, Mapping)]


def verify_negatives() -> list[tuple[str, list[str]]]:
    results: list[tuple[str, list[str]]] = []
    for item in load_negative_manifest():
        filename = str(item.get("file") or "")
        case = load_case(str(item.get("case") or ""))
        report = (NEGATIVES_ROOT / filename).read_text(encoding="utf-8")
        errors = validate_report(report, case.task, case.expected)
        wanted = [str(code) for code in item.get("must_fail") or []]
        for code in wanted:
            if not any(
                error == code or error.startswith(f"{code}:") for error in errors
            ):
                raise MatrixContractError(
                    f"negative {filename} did not trigger {code}; got {errors}"
                )
        if not errors:
            raise MatrixContractError(f"negative {filename} unexpectedly passed")
        results.append((filename, errors))
    return results


def run_matrix(
    *, live: bool = False, case_ids: Sequence[str] = CASE_IDS
) -> list[CaseResult]:
    return [run_case(case_id, live=live) for case_id in case_ids]


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="use configured real LLM")
    parser.add_argument("--case", choices=CASE_IDS, action="append", dest="cases")
    parser.add_argument(
        "--json", action="store_true", help="emit machine-readable summary"
    )
    args = parser.parse_args(argv)
    selected = tuple(args.cases or CASE_IDS)
    try:
        results = run_matrix(live=args.live, case_ids=selected)
        negatives = verify_negatives()
    except (MatrixContractError, OSError, ValueError) as exc:
        print(f"FAIL: {exc}", file=sys.stderr)
        return 1
    if args.json:
        print(
            json.dumps(
                {
                    "live": args.live,
                    "passed": len(results),
                    "total": len(selected),
                    "negative_seeds_rejected": len(negatives),
                    "cases": [
                        {
                            "case_id": item.case_id,
                            "method": item.method,
                            "checks": item.checks,
                        }
                        for item in results
                    ],
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 0
    for item in results:
        mode = "live" if item.live else "offline"
        print(
            f"PASS {item.case_id:24s} method={item.method:11s} "
            f"checks={item.checks:02d} mode={mode}"
        )
    print(f"PASS negatives               rejected={len(negatives)}/{len(negatives)}")
    print(f"SUMMARY {len(results)}/{len(selected)} cases passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
