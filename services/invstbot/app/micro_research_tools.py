"""Run-scoped coding tools, deliberately absent from the ordinary Bot registry.

The P0 artifact has exactly two UTF-8 text files. ``invstbot_bash`` is a small
command grammar implemented in Python, not a shell or a general code executor.
"""
from __future__ import annotations

import asyncio
import inspect
import json
import os
import re
import secrets
import shlex
import stat
from pathlib import Path
from typing import Any, Callable

from .micro_research_validation import (
    ALLOWED_FILES, ASSERTION_ACTIONS, DESIGN_GUIDE, MAX_ACTION_ASSERTIONS, MAX_FILE_BYTES, MAX_PACKAGE_BYTES,
    MicroPolicyError, package_fingerprint, run_browser_check, run_business_acceptance, validate_assertions,
    validate_package,
)
from .micro_research_requirements import (
    extend_acceptance_cases, merge_acceptance, normalize_requirements, requirement_gaps, validate_acceptance_report,
    validate_acceptance_suite, validate_observed_sources, validate_requirement_capacity, validate_verified_sources,
)


def _schema(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {"type": "function", "function": {"name": name, "description": description,
            "parameters": {"type": "object", "properties": properties,
                           "required": required, "additionalProperties": False}}}


_PATH = {"type": "string", "enum": ["manifest.json", "index.html"]}
_ASSERTIONS = {"type": "array", "maxItems": 20, "items": {"type": "object", "properties": {
    "selector": {"type": "string", "maxLength": 200}, "text_contains": {"type": "string", "maxLength": 200},
    "visible": {"type": "boolean"}, "min_count": {"type": "integer", "minimum": 0, "maximum": 100},
    "max_count": {"type": "integer", "minimum": 0, "maximum": 100},
    "after": {
        "type": "object",
        "description": (f"Perform one action before checking this assertion. At most {MAX_ACTION_ASSERTIONS} action "
                        "assertions per check. Include nonempty text_contains, visible, min_count or max_count."),
        "properties": {
            "action": {"type": "string", "enum": list(ASSERTION_ACTIONS)},
            "selector": {"type": "string", "minLength": 1, "maxLength": 200},
            "value": {"type": "string", "maxLength": 200,
                      "description": "Required for fill/select. For press use Enter. Omit for click."},
        },
        "required": ["action", "selector"],
        "additionalProperties": False,
    }}, "required": ["selector"], "additionalProperties": False}}
_MAX_ASSERTION_ARTIFACTS = 32
_MAX_READ_CHARS = 8000
_DEFAULT_READ_CHARS = 4000
_MAX_LOCAL_EDIT_CHARS = 8000
_MAX_DIAGNOSIS_CHARS = 1200
_MAX_PLAN_STEPS = 8
_MAX_PLAN_STEP_CHARS = 400
_RERUN_HINT = ("All self-test results were cleared. Rerun invstbot_test, invstbot_visual_qa and, where available, "
               "invstbot_business_acceptance. The last assertion set is reused unless you submit a new one.")
_OUTER_HTML = re.compile(r"<(html|body)(?:\s[^>]*)?>[\s\S]*</\1\s*>", re.IGNORECASE)
MICRO_TOOL_SCHEMAS = [
    _schema("invstbot_write_file", "Write a UTF-8 artifact file in this run only. Only manifest.json and index.html; 256KiB/file, 384KiB total. No credentials, external dependencies or absolute paths.",
            {"path": _PATH, "content": {"type": "string"}}, ["path", "content"]),
    _schema("invstbot_read_file", "Read an exact source slice by Unicode character offset. Defaults to 4000 characters, at most 8000. Use next_offset to continue reading. Read the target before editing a saved artifact.",
            {"path": _PATH, "offset": {"type": "integer", "minimum": 0},
             "limit": {"type": "integer", "minimum": 1, "maximum": _MAX_READ_CHARS}}, ["path"]),
    _schema("invstbot_edit_file", "Replace a unique exact string in a run artifact. For a saved artifact, read the current target before each edit, use at most 8000 characters in each fragment, and preserve the outer document. Editing invalidates self-test evidence.",
            {"path": _PATH, "old_text": {"type": "string"}, "new_text": {"type": "string"}}, ["path", "old_text", "new_text"]),
    _schema("invstbot_grep", "Literal, bounded search within the two run files. Returns up to 50 matching lines with exact Unicode offsets for invstbot_read_file.",
            {"pattern": {"type": "string", "maxLength": 200}, "path": _PATH}, ["pattern"]),
    _schema("invstbot_bash", "Restricted command grammar, NOT a shell. Only pwd, ls, cat <manifest.json|index.html>, grep <literal> [file], test, visual_qa. No interpreters, scripts, network, pipes, redirects, substitutions or flags.",
            {"command": {"type": "string", "maxLength": 1000}}, ["command"]),
    _schema("invstbot_test", "Validate package contract and run browser smoke tests plus optional declarative CSS selector assertions. Generated scripts are never executed on the server. Missing browser/timeout is failure. Must pass before saving.",
            {"assertions": _ASSERTIONS}, []),
    _schema("invstbot_visual_qa", "Real sandboxed browser DOM checks at 960/360px: headings, text size, accessible controls, #F31549 primary buttons, overflow and console errors. No screenshot input. Missing browser fails closed. Must pass before saving.",
            {"assertions": _ASSERTIONS}, []),
]
_EDIT_PLAN_SCHEMA = _schema(
    "invstbot_plan_edit",
    "After reading the current index.html and manifest.json, describe what you found and submit an ordered plan before editing.",
    {"diagnosis": {"type": "string", "minLength": 1, "maxLength": _MAX_DIAGNOSIS_CHARS},
     "steps": {"type": "array", "minItems": 1, "maxItems": _MAX_PLAN_STEPS,
               "items": {"type": "string", "minLength": 1, "maxLength": _MAX_PLAN_STEP_CHARS}}},
    ["diagnosis", "steps"],
)


def _business_failure_detail(evidence: dict) -> str:
    business = evidence.get("business_acceptance")
    if not isinstance(business, dict):
        return "not_run"
    if business.get("fingerprint") != evidence.get("fingerprint"):
        return "stale"
    parts = [f"status={business.get('status')}"]
    failed = [str(row.get("id")) for row in business.get("results") or []
              if isinstance(row, dict) and row.get("status") != "passed"]
    if failed:
        parts.append("failed_cases=" + ",".join(failed[:5]))
    gaps = [str(row.get("id")) for row in business.get("unverified") or [] if isinstance(row, dict)]
    if gaps:
        parts.append("unverified=" + ",".join(gaps[:5]))
    if business.get("errors"):
        parts.append("errors=" + ",".join(str(error) for error in business["errors"][:3]))
    return ";".join(parts)[:300]


def _edit_plan_text(value: Any, limit: int) -> str:
    if not isinstance(value, str) or len(value) > limit or not value.strip() or "\x00" in value:
        raise MicroPolicyError("invalid_edit_plan")
    try:
        value.encode("utf-8")
    except UnicodeError:
        raise MicroPolicyError("invalid_edit_plan") from None
    return value.strip()


class MicroWorkspace:
    """A trusted caller chooses an absolute, private per-run directory.

    ``audit`` receives bounded metadata, never file bodies or an absolute path.
    ``assert_green`` can consume the server's persisted report on a later request;
    callers must never accept such evidence from an HTTP client or generated file.
    """
    def __init__(self, root: str | Path, *, run_id: str = "", audit: Callable | None = None, edit_only: bool = False,
                 requirements: dict | None = None, base_acceptance: dict | None = None,
                 browser_check: Callable | None = None, business_check: Callable | None = None):
        path = Path(root)
        if not path.is_absolute():
            raise MicroPolicyError("trusted_absolute_workspace_root_required")
        if path.is_symlink():
            raise MicroPolicyError("symlink_workspace_forbidden")
        path.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.root = path.resolve()
        st = self.root.stat()
        if not stat.S_ISDIR(st.st_mode):
            raise MicroPolicyError("workspace_directory_required")
        self._identity = (st.st_dev, st.st_ino)
        self.run_id = str(run_id)[:100]
        self.audit = audit
        self._edit_only = edit_only
        self._inspected_paths: set[str] = set()
        self._read_paths: set[str] = set()
        self._edit_plan: dict[str, Any] | None = None
        self._reports: dict[str, dict] = {}
        self._assertions: dict[str, dict[str, list[dict] | None]] = {}
        # Last accepted assertion set per mode. An edited artifact reuses it until
        # the model submits a replacement set for that artifact.
        self._carried_assertions: dict[str, list[dict]] = {}
        self._assertion_quota_exceeded = False
        self._lock = asyncio.Lock()
        self._browser_check, self._business_check = browser_check, business_check
        self._requirements: dict | None = None
        self._base_acceptance = validate_acceptance_suite({"schema_version": 1, "cases": []} if base_acceptance is None else base_acceptance)
        self._acceptance_suite = self._base_acceptance
        self._verified_sources: list[dict] = []
        if requirements is not None:
            self.set_requirements(requirements)

    @property
    def requirements(self) -> dict | None:
        return json.loads(json.dumps(self._requirements))

    @property
    def acceptance_suite(self) -> dict:
        return json.loads(json.dumps(self._acceptance_suite))

    @property
    def verified_sources(self) -> list[dict]:
        return json.loads(json.dumps(self._verified_sources))

    def export_session_state(self) -> dict:
        """Private server checkpoint; green reports must be rerun after restore."""
        fingerprint = self.snapshot_fingerprint()
        assertions = self._assertions.get(fingerprint, {})
        state = {"schema_version": 1, "fingerprint": fingerprint,
                "requirements": self.requirements, "acceptance_suite": self.acceptance_suite,
                "read_paths": sorted(self._read_paths), "inspected_paths": sorted(self._inspected_paths),
                "edit_plan": self.edit_plan, "verified_sources": self.verified_sources,
                "assertions": json.loads(json.dumps(assertions)),
                "assertion_quota_exceeded": self._assertion_quota_exceeded}
        if self._carried_assertions:
            # Optional so checkpoints without carried assertions keep the original shape.
            state["carried_assertions"] = json.loads(json.dumps(self._carried_assertions))
        raw = json.dumps(state, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        if len(raw.encode()) > 256 * 1024:
            raise MicroPolicyError("coding_checkpoint_capacity_exceeded")
        return json.loads(raw)

    def restore_session_state(self, state: dict) -> None:
        if (not isinstance(state, dict) or set(state) - {"carried_assertions"} != {"schema_version", "fingerprint", "requirements",
                "acceptance_suite", "read_paths", "inspected_paths", "edit_plan", "verified_sources", "assertions", "assertion_quota_exceeded"}
                or type(state.get("schema_version")) is not int or state["schema_version"] != 1
                or state.get("fingerprint") != self.snapshot_fingerprint()):
            raise MicroPolicyError("coding_checkpoint_artifact_mismatch")
        raw = json.dumps(state, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        if len(raw.encode()) > 256 * 1024:
            raise MicroPolicyError("coding_checkpoint_capacity_exceeded")
        state = json.loads(raw)
        suite = validate_acceptance_suite(state["acceptance_suite"])
        retained_cases = {row["id"]: row for row in suite["cases"]}
        if any(retained_cases.get(row["id"]) != row for row in self._acceptance_suite["cases"]):
            raise MicroPolicyError("coding_checkpoint_acceptance_regression")
        requirements = None
        if state["requirements"] is not None:
            requirements = normalize_requirements(state["requirements"], original_request=state["requirements"].get("original_request"))
            merge_acceptance(suite, requirements)
            for row in requirements["acceptance"]:
                if row not in suite["cases"]:
                    raise MicroPolicyError("coding_checkpoint_acceptance_incomplete")
            if self._requirements is not None:
                for field in ("functions", "data_needs", "acceptance"):
                    current = {row["id"]: row for row in requirements[field]}
                    if any(current.get(row["id"]) != row for row in self._requirements[field]):
                        raise MicroPolicyError("coding_checkpoint_requirements_regression")
            validate_requirement_capacity(requirements, suite)
        elif suite["cases"]:
            raise MicroPolicyError("coding_checkpoint_requirements_missing")
        elif self._requirements is not None:
            raise MicroPolicyError("coding_checkpoint_requirements_regression")
        for field in ("read_paths", "inspected_paths"):
            paths = state[field]
            if (not isinstance(paths, list) or len(paths) > 2 or any(not isinstance(path, str) or path not in ALLOWED_FILES for path in paths)
                    or len(set(paths)) != len(paths)):
                raise MicroPolicyError("coding_checkpoint_invalid_paths")
        plan = state["edit_plan"]
        if plan is not None:
            if not self._edit_only or not isinstance(plan, dict) or set(plan) != {"diagnosis", "steps"}:
                raise MicroPolicyError("coding_checkpoint_invalid_edit_plan")
            if not isinstance(plan["steps"], list) or not 1 <= len(plan["steps"]) <= _MAX_PLAN_STEPS:
                raise MicroPolicyError("coding_checkpoint_invalid_edit_plan")
            plan = {"diagnosis": _edit_plan_text(plan["diagnosis"], _MAX_DIAGNOSIS_CHARS),
                    "steps": [_edit_plan_text(step, _MAX_PLAN_STEP_CHARS) for step in plan["steps"]]}
        sources = validate_verified_sources(state["verified_sources"])
        assertions = state["assertions"]
        if not isinstance(assertions, dict) or set(assertions) - {"test", "visual_qa"}:
            raise MicroPolicyError("coding_checkpoint_invalid_assertions")
        restored = {name: None if items is None else validate_assertions(items) for name, items in assertions.items()}
        carried = state.get("carried_assertions", {})
        if not isinstance(carried, dict) or set(carried) - {"test", "visual_qa"} or any(not items for items in carried.values()):
            raise MicroPolicyError("coding_checkpoint_invalid_assertions")
        carried = {name: validate_assertions(items) for name, items in carried.items()}
        quota_exceeded = state["assertion_quota_exceeded"]
        if type(quota_exceeded) is not bool:
            raise MicroPolicyError("coding_checkpoint_invalid_assertions")
        # Commit only after every field has validated. No persisted green result
        # survives a takeover, even when the artifact bytes are unchanged.
        self._base_acceptance = suite
        self._acceptance_suite = suite
        self._requirements = requirements
        self._read_paths = set(state["read_paths"])
        self._inspected_paths = set(state["inspected_paths"])
        self._edit_plan = plan
        self._verified_sources = sources
        self._assertions = {state["fingerprint"]: restored} if restored else {}
        self._carried_assertions = carried
        self._assertion_quota_exceeded = quota_exceeded
        self._reports.clear()

    def set_requirements(self, requirements: dict) -> dict:
        normalized = normalize_requirements(requirements, original_request=requirements.get("original_request"))
        if self._requirements is not None:
            # Accepted requirements are an append-only contract within this
            # run, including a saved version's inherited needs/functions.
            for field in ("functions", "data_needs"):
                retained = {row["id"]: row for row in self._requirements[field]}
                for row in normalized[field]:
                    if row["id"] in retained and retained[row["id"]] != row:
                        raise ValueError("accepted_requirement_cannot_be_replaced:" + row["id"])
                    retained[row["id"]] = row
                normalized[field] = list(retained.values())
            normalized["acceptance"] = merge_acceptance(
                {"schema_version": 1, "cases": self._requirements["acceptance"]}, normalized)["cases"]
            normalized = normalize_requirements(normalized, original_request=normalized["original_request"])
        suite = merge_acceptance(self._acceptance_suite, normalized)
        validate_requirement_capacity(normalized, suite)
        self._requirements, self._acceptance_suite = normalized, suite
        self._reports.pop("business_acceptance", None)
        return self.requirements

    def revise_acceptance(self, cases) -> dict:
        """Fill missing coverage. This step is not a repair round."""
        if self._requirements is None:
            raise ValueError("requirement_plan_missing")
        if not isinstance(cases, list) or not cases:
            raise ValueError("acceptance_revision_required")
        suite = extend_acceptance_cases(self._acceptance_suite, cases)
        known = {row["id"] for row in self._requirements["functions"]}
        if any(row["function_id"] not in known for row in suite["cases"]):
            raise ValueError("acceptance_must_reference_requirement_function")
        normalized = {**self._requirements, "acceptance": suite["cases"]}
        validate_requirement_capacity(normalized, suite)
        self._requirements, self._acceptance_suite = normalized, suite
        self._reports.pop("business_acceptance", None)
        gaps = requirement_gaps(self._requirements, self._acceptance_suite, verified_sources=self._verified_sources)
        return {"ok": True, "acceptance_revised": True, "counts_as_repair": False,
                "acceptance_case_count": len(suite["cases"]), "capability_gaps": gaps,
                "message": "已补上验收覆盖。这一步不计入修复次数；缺口还在就不能封存或发布。"}

    def record_source_verification(self, method: str, params: dict, result: dict) -> None:
        """Called only after the trusted external dispatcher returns successfully."""
        import hashlib
        if method not in {"web_read", "mcp_read"} or not isinstance(params, dict) or not isinstance(result, dict) or result.get("read_only") is not True:
            return
        if method == "web_read":
            if not isinstance(result.get("text"), str) or not result["text"].strip():
                return
            source = {"url": params.get("url")}
        else:
            if (params.get("action", "call") != "call" or result.get("server") != params.get("server")
                    or result.get("tool") != params.get("tool") or not isinstance(result.get("content"), list)
                    or not any(isinstance(row, dict) and row.get("type") == "text" and str(row.get("text", "")).strip()
                               for row in result["content"])):
                return
            source = {"server": params.get("server"), "tool": params.get("tool"), "arguments": params.get("arguments", {})}
        evidence = {"method": method, "source": source, "scope": "read_only_source",
                    "result_fingerprint": hashlib.sha256(json.dumps(result, sort_keys=True, ensure_ascii=False).encode()).hexdigest()}
        verified = validate_verified_sources([evidence])[0]
        if verified not in self._verified_sources and len(self._verified_sources) < 32:
            self._verified_sources.append(verified)
        self._reports.pop("business_acceptance", None)

    async def run_business_acceptance(self) -> dict:
        try:
            package = self.read_package()
        except MicroPolicyError as exc:
            report = {"schema_version": 1, "scope": "deterministic_browser", "fingerprint": self.snapshot_fingerprint(),
                      "suite": self.acceptance_suite, "sources": [], "status": "failed", "ok": False,
                      "stage": "contract", "results": [], "errors": [str(exc)], "unverified": []}
            self._reports["business_acceptance"] = report
            return report
        fingerprint = package["fingerprint"]
        gaps = requirement_gaps(self._requirements, self._acceptance_suite, verified_sources=self._verified_sources)
        report = {"schema_version": 1, "scope": "deterministic_browser", "fingerprint": fingerprint,
                  "suite": self.acceptance_suite, "sources": json.loads(json.dumps(self._verified_sources)),
                  "status": "unverified", "ok": False, "results": [], "errors": [], "unverified": gaps, "observed_sources": []}
        if not gaps:
            outcome = await (self._business_check or run_business_acceptance)(package["html"], suite=self.acceptance_suite,
                                                   permissions=package["manifest"]["permissions"], verified_sources=self._verified_sources)
            report.update(results=outcome.get("results", []), errors=outcome.get("errors", []),
                          status="passed" if outcome.get("ok") is True else "failed", ok=outcome.get("ok") is True)
            try:
                report["observed_sources"] = validate_observed_sources(outcome.get("observed_sources", []), self._verified_sources)
            except ValueError:
                report.update(ok=False, status="failed", errors=[*report["errors"], "external_source_not_verified"])
        if self.fingerprint() != fingerprint:
            report.update(ok=False, status="failed", errors=["artifact_changed_during_business_acceptance"])
        self._reports["business_acceptance"] = report
        return json.loads(json.dumps(report))

    @staticmethod
    def schemas(*, edit_only: bool = False) -> list[dict]:
        # Return a copy: one session must not mutate another session's tool set.
        schemas = MICRO_TOOL_SCHEMAS
        if edit_only:
            schemas = [schema for schema in schemas if schema["function"]["name"] != "invstbot_write_file"]
            schemas.append(_EDIT_PLAN_SCHEMA)
        return json.loads(json.dumps(schemas))

    @property
    def edit_inspected(self) -> bool:
        return self._edit_only and self._read_paths == ALLOWED_FILES

    @property
    def edit_plan(self) -> dict[str, Any] | None:
        if self._edit_plan is None:
            return None
        return {"diagnosis": self._edit_plan["diagnosis"], "steps": list(self._edit_plan["steps"])}

    def _open_root(self) -> int:
        fd = os.open(self.root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        st = os.fstat(fd)
        if (st.st_dev, st.st_ino) != self._identity:
            os.close(fd)
            raise MicroPolicyError("workspace_replaced")
        return fd

    @staticmethod
    def _path(path: Any) -> str:
        if not isinstance(path, str) or path not in ALLOWED_FILES:
            raise MicroPolicyError("path_not_in_run_artifact_allowlist")
        return path

    @staticmethod
    def _read_at(fd: int, name: str) -> str:
        flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK
        try:
            file_fd = os.open(name, flags, dir_fd=fd)
        except FileNotFoundError:
            raise MicroPolicyError("file_not_found:" + name) from None
        except OSError:
            raise MicroPolicyError("unsafe_file:" + name) from None
        try:
            st = os.fstat(file_fd)
            if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                raise MicroPolicyError("regular_unlinked_text_file_required:" + name)
            if st.st_size > MAX_FILE_BYTES:
                raise MicroPolicyError("file_quota_exceeded:" + name)
            data = os.read(file_fd, MAX_FILE_BYTES + 1)
            if len(data) > MAX_FILE_BYTES or b"\x00" in data:
                raise MicroPolicyError("text_file_required:" + name)
            try:
                return data.decode("utf-8", errors="strict")
            except UnicodeError:
                raise MicroPolicyError("text_utf8_required:" + name) from None
        finally:
            os.close(file_fd)

    def _files(self, *, complete: bool = False) -> dict[str, str]:
        fd = self._open_root()
        try:
            names = os.listdir(fd)
            if set(names) - ALLOWED_FILES:
                raise MicroPolicyError("unexpected_workspace_file")
            files = {name: self._read_at(fd, name) for name in sorted(names)}
            if complete and set(files) != ALLOWED_FILES:
                raise MicroPolicyError("package_requires_only_manifest_json_and_index_html")
            if sum(len(v.encode("utf-8")) for v in files.values()) > MAX_PACKAGE_BYTES:
                raise MicroPolicyError("package_quota_exceeded")
            return files
        finally:
            os.close(fd)

    def fingerprint(self) -> str:
        return package_fingerprint(self._files(complete=True))

    def snapshot_fingerprint(self) -> str:
        return package_fingerprint(self._files())

    def read_package(self) -> dict[str, Any]:
        return validate_package(self._files(complete=True))

    def install_saved_package(self, files: dict[str, str]) -> None:
        """Copy a server-owned saved package into an empty run workspace.

        The caller supplies only the two model-owned files. Server fields such
        as app id and version must already have been removed; this refuses a
        workspace that already contains anything.
        """
        if set(files) != ALLOWED_FILES or any(not isinstance(files[name], str) for name in ALLOWED_FILES):
            raise MicroPolicyError("saved_package_must_be_manifest_and_html")
        if self._files():
            raise MicroPolicyError("saved_package_requires_empty_workspace")
        validate_package(files)
        for name in ("manifest.json", "index.html"):
            written = self._write(name, files[name])
            if written.get("ok") is not True:
                raise MicroPolicyError("saved_package_install_failed")

    def assert_green(self, report: dict | None = None) -> dict:
        fingerprint = self.fingerprint()
        evidence = report or {"status": "passed", "fingerprint": fingerprint, **self._reports}
        if (not isinstance(evidence, dict) or evidence.get("status") != "passed"
                or evidence.get("fingerprint") != fingerprint):
            raise MicroPolicyError("self_test_not_green_for_current_artifact")
        for key in ("test", "visual_qa"):
            check = evidence.get(key)
            if not isinstance(check, dict) or check.get("ok") is not True or check.get("fingerprint") != fingerprint:
                state = ("not_run" if not isinstance(check, dict) else
                         "stale" if check.get("fingerprint") != fingerprint else "failed")
                raise MicroPolicyError(f"self_test_not_green_for_current_artifact:{key}:{state}")
        if self._requirements is not None or self._base_acceptance["cases"] or "business_acceptance" in evidence or "requirements" in evidence:
            if report is None:
                evidence.update(requirements=self.requirements, acceptance_suite=self.acceptance_suite)
            if self._requirements is not None and evidence.get("requirements") != self._requirements:
                raise MicroPolicyError("requirement_plan_changed_since_acceptance")
            try:
                validate_acceptance_report(evidence, base_acceptance=self._base_acceptance)
            except (TypeError, ValueError) as exc:
                reason = str(exc)
                if reason == "business_acceptance_not_green":
                    reason += ":" + _business_failure_detail(evidence)
                raise MicroPolicyError(reason) from None
        return json.loads(json.dumps(evidence))

    async def _audit(self, name: str, args: dict, result: dict):
        if not self.audit:
            return
        event = {"run_id": self.run_id, "tool": name, "ok": result.get("ok") is True}
        path = args.get("path")
        if isinstance(path, str) and path in ALLOWED_FILES:
            import hashlib
            event["path_hash"] = hashlib.sha256(path.encode()).hexdigest()
        if result.get("policy_reason"):
            event["policy_reason"] = result["policy_reason"][:300]
        try:
            pending = self.audit(event)
            if inspect.isawaitable(pending): await pending
        except Exception:
            # Caller handles durable run-level auditing; never expose backend data.
            pass

    def _write(self, path: str, content: str) -> dict:
        name = self._path(path)
        if not isinstance(content, str) or "\x00" in content:
            raise MicroPolicyError("text_utf8_required")
        try: data = content.encode("utf-8")
        except UnicodeError: raise MicroPolicyError("text_utf8_required") from None
        if len(data) > MAX_FILE_BYTES:
            raise MicroPolicyError("file_quota_exceeded")
        files = self._files()
        changed = files.get(name) != content
        files[name] = content
        if sum(len(v.encode("utf-8")) for v in files.values()) > MAX_PACKAGE_BYTES:
            raise MicroPolicyError("package_quota_exceeded")
        fd = self._open_root()
        temp_name = ".write-" + secrets.token_hex(12)
        try:
            # A target symlink/hardlink is never followed or silently repaired.
            try:
                st = os.stat(name, dir_fd=fd, follow_symlinks=False)
                if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1:
                    raise MicroPolicyError("unsafe_target_file")
            except FileNotFoundError:
                pass
            write_fd = os.open(temp_name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
            try:
                with os.fdopen(write_fd, "wb") as stream:
                    stream.write(data)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(temp_name, name, src_dir_fd=fd, dst_dir_fd=fd)
            finally:
                try: os.unlink(temp_name, dir_fd=fd)
                except FileNotFoundError: pass
        finally:
            os.close(fd)
        if changed:
            self._inspected_paths.discard(name)
        self._reports.clear()
        return {"ok": True, "path": name, "bytes": len(data), "self_tests_invalidated": True,
                "next": _RERUN_HINT}

    def _read_file(self, path: Any, offset: Any = 0, limit: Any = _DEFAULT_READ_CHARS) -> dict:
        name = self._path(path)
        if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= _MAX_READ_CHARS:
            raise MicroPolicyError("invalid_read_range")
        content = self._file_content(name)
        if offset > len(content):
            raise MicroPolicyError("read_offset_out_of_bounds")
        end = min(offset + limit, len(content))
        shown = content[offset:end]
        self._record_read(name, shown)
        return {"ok": True, "path": name, "content": shown, "offset": offset,
                "total_chars": len(content), "next_offset": end if end < len(content) else None,
                "truncated": end < len(content)}

    def _record_read(self, name: str, shown: str) -> None:
        if shown:
            self._inspected_paths.add(name)
            self._read_paths.add(name)

    def _plan_edit(self, diagnosis: Any, steps: Any) -> dict:
        if not self.edit_inspected:
            raise MicroPolicyError("inspect_saved_files_before_plan")
        if not isinstance(steps, list) or not 1 <= len(steps) <= _MAX_PLAN_STEPS:
            raise MicroPolicyError("invalid_edit_plan")
        self._edit_plan = {"diagnosis": _edit_plan_text(diagnosis, _MAX_DIAGNOSIS_CHARS),
                           "steps": [_edit_plan_text(step, _MAX_PLAN_STEP_CHARS) for step in steps]}
        return {"ok": True, "plan_accepted": True}

    def _file_content(self, name: str) -> str:
        files = self._files()
        if name not in files:
            raise MicroPolicyError("file_not_found:" + name)
        return files[name]

    def _edit(self, path: Any, old: Any, new: Any) -> dict:
        name = self._path(path)
        if not isinstance(old, str) or not old or not isinstance(new, str):
            raise MicroPolicyError("nonempty_exact_edit_required")
        if self._edit_only:
            if self._edit_plan is None:
                raise MicroPolicyError("plan_required_before_local_edit")
            if name not in self._inspected_paths:
                raise MicroPolicyError("read_target_before_local_edit")
        content = self._file_content(name)
        if self._edit_only and (max(len(old), len(new)) > _MAX_LOCAL_EDIT_CHARS
                                or old.strip() == content.strip()
                                or (name == "index.html" and (_OUTER_HTML.search(old) or _OUTER_HTML.search(new)))):
            raise MicroPolicyError("localized_edit_required")
        if content.count(old) != 1:
            raise MicroPolicyError("edit_match_must_be_unique")
        return self._write(name, content.replace(old, new, 1))

    def _grep(self, pattern: Any, path: str | None = None) -> dict:
        if not isinstance(pattern, str) or not pattern or len(pattern) > 200 or "\x00" in pattern:
            raise MicroPolicyError("literal_search_pattern_required_max_200")
        files = self._files()
        if path is not None:
            name = self._path(path)
            if name not in files: raise MicroPolicyError("file_not_found:" + name)
            files = {name: files[name]}
        matches = []
        truncated = False
        for name, content in files.items():
            line_start = 0
            for line_number, line in enumerate(content.splitlines(keepends=True), 1):
                column = line.find(pattern)
                if column >= 0:
                    if len(matches) >= 50:
                        truncated = True
                        break
                    excerpt_start = max(0, column - 100)
                    matches.append({"path": name, "line": line_number, "offset": line_start + column,
                                    "text": line[excerpt_start:excerpt_start + 400].rstrip("\r\n")})
                    self._inspected_paths.add(name)
                line_start += len(line)
        return {"ok": True, "matches": matches, "truncated": truncated}

    async def _check(self, mode: str, assertions: Any = None) -> dict:
        assertions = validate_assertions(assertions)
        try:
            package = self.read_package()
        except MicroPolicyError as exc:
            result = {"ok": False, "errors": [str(exc)], "stage": "contract"}
            self._reports.pop(mode, None)
            return result
        fingerprint = package["fingerprint"]
        checks = self._assertions.get(fingerprint, {})
        if mode in checks:
            retained = checks[mode]
        elif assertions:
            # A changed artifact may replace a set that no longer fits it.
            retained = []
        else:
            retained = [dict(assertion) for assertion in self._carried_assertions.get(mode, [])]
        if assertions and not self._assertion_quota_exceeded and retained is not None:
            if fingerprint not in self._assertions and len(self._assertions) >= _MAX_ASSERTION_ARTIFACTS:
                self._assertion_quota_exceeded = True
            else:
                combined = list(retained)
                for assertion in assertions:
                    if assertion not in combined:
                        combined.append(dict(assertion))
                action_count = sum("after" in assertion for assertion in combined)
                within_quota = len(combined) <= _ASSERTIONS["maxItems"] and action_count <= MAX_ACTION_ASSERTIONS
                retained = combined if within_quota else None
                self._assertions.setdefault(fingerprint, {})[mode] = retained
        if retained and not self._assertion_quota_exceeded:
            self._carried_assertions[mode] = [dict(assertion) for assertion in retained]
        if self._assertion_quota_exceeded or retained is None:
            result = {"ok": False, "errors": ["assertion_quota_exceeded"]}
        else:
            # Server smoke checks must exercise every explicit assertion already
            # submitted against this exact artifact, even after a same-byte write.
            result = await (self._browser_check or run_browser_check)(package["html"], mode=mode, assertions=retained,
                                             permissions=package["manifest"]["permissions"])
        result.update({"fingerprint": fingerprint, "stage": mode})
        if self.fingerprint() != fingerprint:
            result.update({"ok": False, "errors": ["artifact_changed_during_test"]})
        self._reports[mode] = result
        return result

    async def _bash(self, command: Any) -> dict:
        if not isinstance(command, str) or not command.strip() or len(command) > 1000:
            raise MicroPolicyError("invalid_restricted_command")
        # shlex only tokenizes; no string is ever handed to a shell/subprocess.
        if re.search(r"[\n\r;&|<>`$\\\x00]", command):
            raise MicroPolicyError("shell_operators_and_substitution_forbidden")
        try: words = shlex.split(command)
        except ValueError: raise MicroPolicyError("invalid_restricted_command") from None
        if words == ["pwd"]:
            return {"ok": True, "stdout": ".\n"}
        if words == ["ls"]:
            return {"ok": True, "stdout": "\n".join(self._files()) + "\n"}
        if words and words[0] == "cat" and len(words) == 2:
            name = self._path(words[1])
            content = self._file_content(name)
            limit = _MAX_READ_CHARS if self._edit_only else 20000
            shown = content[:limit]
            self._record_read(name, shown)
            return {"ok": True, "stdout": shown, "truncated": len(content) > limit}
        if words and words[0] == "grep" and len(words) in {2, 3} and not words[1].startswith("-"):
            return self._grep(words[1], words[2] if len(words) == 3 else None)
        if words == ["test"]: return await self._check("test")
        if words == ["visual_qa"]: return await self._check("visual_qa")
        raise MicroPolicyError("command_not_allowed:only_pwd_ls_cat_grep_test_visual_qa")

    async def execute(self, name: str, args: dict) -> dict:
        if not isinstance(args, dict):
            return {"ok": False, "error": "工具参数应为对象", "policy_reason": "object_arguments_required"}
        async with self._lock:
            try:
                allowed = {s["function"]["name"]: s["function"]["parameters"] for s in MICRO_TOOL_SCHEMAS}
                if self._edit_only:
                    allowed["invstbot_plan_edit"] = _EDIT_PLAN_SCHEMA["function"]["parameters"]
                if name not in allowed: raise MicroPolicyError("unknown_micro_tool")
                schema = allowed[name]
                if set(args) - set(schema["properties"]) or any(key not in args for key in schema["required"]):
                    raise MicroPolicyError("invalid_tool_arguments")
                if name == "invstbot_write_file":
                    if self._edit_only:
                        raise MicroPolicyError("full_write_disabled_for_saved_artifact")
                    result = self._write(args["path"], args["content"])
                elif name == "invstbot_read_file":
                    result = self._read_file(**args)
                elif name == "invstbot_plan_edit":
                    result = self._plan_edit(**args)
                elif name == "invstbot_edit_file":
                    result = self._edit(args["path"], args["old_text"], args["new_text"])
                elif name == "invstbot_grep": result = self._grep(**args)
                elif name == "invstbot_bash": result = await self._bash(args["command"])
                else: result = await self._check("test" if name == "invstbot_test" else "visual_qa", args.get("assertions"))
            except (MicroPolicyError, OSError) as exc:
                reason = str(exc) if isinstance(exc, MicroPolicyError) else "workspace_io_failed"
                result = {"ok": False, "error": "操作未通过微投研安全检查", "policy_reason": reason}
            await self._audit(name, args, result)
            return result
