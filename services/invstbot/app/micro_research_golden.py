"""Golden regression set for the micro-research acceptance gate.

Each case is a fixed package (manifest + index.html) with the requirement plan
and self-test assertions a coding session would submit, plus the expected
verdict. Positive cases must clear every gate; negative cases must be rejected
at a specific stage. Together they pin both directions of the gate: a validator
change that starts rejecting good apps, or starts passing broken ones, fails
the run.

    python -m app.micro_research_golden            # full run, real browser
    python -m app.micro_research_golden --offline  # contract/requirement gates only
"""
from __future__ import annotations

import argparse
import asyncio
import json
import sys
import time
from pathlib import Path
from typing import Any

CASES_DIR = Path(__file__).with_name("micro_research_golden_cases")
STAGES = ("static", "requirements", "test", "visual_qa", "business")
BROWSER_STAGES = frozenset({"test", "visual_qa", "business"})


def load_cases(directory: Path = CASES_DIR) -> list[dict]:
    cases = []
    for folder in sorted(path for path in directory.iterdir() if path.is_dir()):
        spec = json.loads((folder / "case.json").read_text(encoding="utf-8"))
        spec["files"] = {name: (folder / name).read_text(encoding="utf-8") for name in ("manifest.json", "index.html")}
        if spec.get("id") != folder.name:
            raise ValueError(f"golden case id must match its folder: {folder.name}")
        expect = spec.get("expect") or {}
        if expect.get("outcome") not in {"pass", "fail"} or (
                expect["outcome"] == "fail" and expect.get("stage") not in STAGES):
            raise ValueError(f"golden case has an invalid expectation: {folder.name}")
        cases.append(spec)
    return cases


async def run_case(case: dict, *, browser: bool = True) -> dict:
    from .micro_research_requirements import normalize_requirements, requirement_gaps
    from .micro_research_validation import (
        MicroPolicyError, run_browser_check, run_business_acceptance, validate_assertions, validate_package,
    )

    stages: list[dict] = []

    def record(stage: str, ok: bool, errors: list, started: float) -> bool:
        stages.append({"stage": stage, "ok": ok, "errors": [str(error)[:300] for error in errors][:20],
                       "duration_ms": int((time.monotonic() - started) * 1000)})
        return ok

    started = time.monotonic()
    try:
        package = validate_package(case["files"])
    except MicroPolicyError as exc:
        record("static", False, str(exc).split(";"), started)
        return _verdict(case, stages, browser)
    record("static", True, [], started)

    started = time.monotonic()
    try:
        requirements = normalize_requirements(case["requirements"], original_request=case["request"])
        suite = {"schema_version": 1, "cases": requirements["acceptance"]}
        gaps = requirement_gaps(requirements, suite)
        assertions = validate_assertions(case.get("test_assertions") or [])
    except (MicroPolicyError, ValueError) as exc:
        record("requirements", False, [str(exc)], started)
        return _verdict(case, stages, browser)
    if not record("requirements", not gaps, [gap["id"] + ":" + gap["reason"] for gap in gaps], started):
        return _verdict(case, stages, browser)
    if not browser:
        return _verdict(case, stages, browser)

    permissions = package["manifest"]["permissions"]
    for stage in ("test", "visual_qa"):
        started = time.monotonic()
        result = await run_browser_check(package["html"], mode=stage, assertions=assertions, permissions=permissions)
        if not record(stage, result.get("ok") is True, result.get("errors") or [], started):
            return _verdict(case, stages, browser)
    started = time.monotonic()
    result = await run_business_acceptance(package["html"], suite=suite, permissions=permissions)
    failed_cases = [row["id"] + ":" + ",".join(row.get("errors") or []) for row in result.get("results") or []
                    if row.get("status") != "passed"]
    record("business", result.get("ok") is True, [*(result.get("errors") or []), *failed_cases], started)
    return _verdict(case, stages, browser)


def _verdict(case: dict, stages: list[dict], browser: bool) -> dict:
    expect = case["expect"]
    failed = next((row for row in stages if not row["ok"]), None)
    if failed is None:
        reached = stages[-1]["stage"] if stages else None
        complete = reached == "business"
        if expect["outcome"] == "pass":
            matched = complete or (not browser and reached == "requirements")
        else:
            # A negative case expected at a browser stage is undecided offline.
            matched = None if not browser and expect["stage"] in BROWSER_STAGES else False
        outcome = "pass" if complete else "partial"
    else:
        outcome = "fail"
        matched = (expect["outcome"] == "fail" and failed["stage"] == expect["stage"]
                   and (not expect.get("error_prefix")
                        or any(error.startswith(expect["error_prefix"]) for error in failed["errors"])))
    return {"id": case["id"], "category": case.get("category"), "expected": expect, "outcome": outcome,
            "failed_stage": failed["stage"] if failed else None, "matched": matched, "stages": stages}


async def run_all(cases: list[dict] | None = None, *, browser: bool = True, only: set[str] | None = None) -> dict:
    cases = load_cases() if cases is None else cases
    selected = [case for case in cases if not only or case["id"] in only]
    started = time.monotonic()
    results = []
    for case in selected:
        results.append(await run_case(case, browser=browser))
    regressions = [row["id"] for row in results if row["matched"] is False]
    return {"ok": not regressions, "mode": "browser" if browser else "offline", "cases": len(results),
            "regressions": regressions, "undecided": [row["id"] for row in results if row["matched"] is None],
            "duration_ms": int((time.monotonic() - started) * 1000), "results": results}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--offline", action="store_true", help="skip browser stages")
    parser.add_argument("--case", action="append", default=[], help="run only this case id (repeatable)")
    parser.add_argument("--json", action="store_true", help="print the full JSON report")
    args = parser.parse_args(argv)
    browser = not args.offline
    if browser:
        from .micro_research_validation import browser_preflight
        preflight = browser_preflight()
        if not preflight["ok"]:
            print(f"browser unavailable: {preflight['reason']} (use --offline)", file=sys.stderr)
            return 2
    report = asyncio.run(run_all(browser=browser, only=set(args.case) or None))
    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for row in report["results"]:
            mark = {True: "ok  ", False: "FAIL", None: "skip"}[row["matched"]]
            seconds = sum(stage["duration_ms"] for stage in row["stages"]) / 1000
            detail = "" if row["matched"] else f" got={row['outcome']}@{row['failed_stage']} " + json.dumps(
                next((s["errors"] for s in row["stages"] if not s["ok"]), []), ensure_ascii=False)[:400]
            print(f"{mark} {row['id']:<28} expect={row['expected']['outcome']}"
                  f"{'@' + row['expected']['stage'] if row['expected'].get('stage') else ''} {seconds:.1f}s{detail}")
        print(f"{report['cases']} cases, {len(report['regressions'])} regressions, "
              f"{len(report['undecided'])} undecided, {report['duration_ms'] / 1000:.1f}s ({report['mode']})")
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    sys.exit(main())
