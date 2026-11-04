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
    ALLOWED_FILES, DESIGN_GUIDE, MAX_FILE_BYTES, MAX_PACKAGE_BYTES,
    MicroPolicyError, package_fingerprint, run_browser_check, validate_assertions,
    validate_package,
)


def _schema(name: str, description: str, properties: dict, required: list[str]) -> dict:
    return {"type": "function", "function": {"name": name, "description": description,
            "parameters": {"type": "object", "properties": properties,
                           "required": required, "additionalProperties": False}}}


_PATH = {"type": "string", "enum": ["manifest.json", "index.html"]}
_ASSERTIONS = {"type": "array", "maxItems": 20, "items": {"type": "object", "properties": {
    "selector": {"type": "string", "maxLength": 200}, "text_contains": {"type": "string", "maxLength": 200},
    "visible": {"type": "boolean"}, "min_count": {"type": "integer", "minimum": 0, "maximum": 100},
    "max_count": {"type": "integer", "minimum": 0, "maximum": 100}}, "required": ["selector"], "additionalProperties": False}}
MICRO_TOOL_SCHEMAS = [
    _schema("invstbot_write_file", "Write a UTF-8 artifact file in this run only. Only manifest.json and index.html; 256KiB/file, 384KiB total. No credentials, external dependencies or absolute paths.",
            {"path": _PATH, "content": {"type": "string"}}, ["path", "content"]),
    _schema("invstbot_edit_file", "Replace a unique exact string in a run artifact. old_text must match exactly once; cannot edit outside this run. Editing invalidates self-test evidence.",
            {"path": _PATH, "old_text": {"type": "string"}, "new_text": {"type": "string"}}, ["path", "old_text", "new_text"]),
    _schema("invstbot_grep", "Literal, bounded content search within the two run files; never a shell/regex. Returns up to 50 matching lines.",
            {"pattern": {"type": "string", "maxLength": 200}, "path": _PATH}, ["pattern"]),
    _schema("invstbot_bash", "Restricted command grammar, NOT a shell. Only pwd, ls, cat <manifest.json|index.html>, grep <literal> [file], test, visual_qa. No interpreters, scripts, network, pipes, redirects, substitutions or flags.",
            {"command": {"type": "string", "maxLength": 1000}}, ["command"]),
    _schema("invstbot_test", "Validate package contract and run browser smoke tests plus optional declarative CSS selector assertions. Generated scripts are never executed on the server. Missing browser/timeout is failure. Must pass before saving.",
            {"assertions": _ASSERTIONS}, []),
    _schema("invstbot_visual_qa", "Real sandboxed browser DOM checks at 960/360px: headings, text size, accessible controls, #F31549 primary buttons, overflow and console errors. No screenshot input. Missing browser fails closed. Must pass before saving.",
            {"assertions": _ASSERTIONS}, []),
]


class MicroWorkspace:
    """A trusted caller chooses an absolute, private per-run directory.

    ``audit`` receives bounded metadata, never file bodies or an absolute path.
    ``assert_green`` can consume the server's persisted report on a later request;
    callers must never accept such evidence from an HTTP client or generated file.
    """
    def __init__(self, root: str | Path, *, run_id: str = "", audit: Callable | None = None):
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
        self._reports: dict[str, dict] = {}
        self._lock = asyncio.Lock()

    @staticmethod
    def schemas() -> list[dict]:
        # Return a copy: one session must not mutate another session's tool set.
        return json.loads(json.dumps(MICRO_TOOL_SCHEMAS))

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
                raise MicroPolicyError("self_test_not_green_for_current_artifact:" + key)
        return json.loads(json.dumps(evidence))

    async def _audit(self, name: str, args: dict, result: dict):
        if not self.audit:
            return
        event = {"run_id": self.run_id, "tool": name, "ok": result.get("ok") is True}
        if args.get("path") in ALLOWED_FILES:
            import hashlib
            event["path_hash"] = hashlib.sha256(args["path"].encode()).hexdigest()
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
        self._reports.clear()
        return {"ok": True, "path": name, "bytes": len(data), "self_tests_invalidated": True}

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
            for line_number, line in enumerate(content.splitlines(), 1):
                if pattern in line:
                    if len(matches) >= 50:
                        truncated = True
                        break
                    matches.append({"path": name, "line": line_number, "text": line[:400]})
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
        result = await run_browser_check(package["html"], mode=mode, assertions=assertions, permissions=package["manifest"]["permissions"])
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
            files = self._files()
            if name not in files: raise MicroPolicyError("file_not_found:" + name)
            content = files[name]
            return {"ok": True, "stdout": content[:20000], "truncated": len(content) > 20000}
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
                if name not in allowed: raise MicroPolicyError("unknown_micro_tool")
                schema = allowed[name]
                if set(args) - set(schema["properties"]) or any(key not in args for key in schema["required"]):
                    raise MicroPolicyError("invalid_tool_arguments")
                if name == "invstbot_write_file": result = self._write(args["path"], args["content"])
                elif name == "invstbot_edit_file":
                    path = self._path(args["path"])
                    old, new = args["old_text"], args["new_text"]
                    if not isinstance(old, str) or not old or not isinstance(new, str):
                        raise MicroPolicyError("nonempty_exact_edit_required")
                    files = self._files()
                    if path not in files: raise MicroPolicyError("file_not_found:" + path)
                    content = files[path]
                    if content.count(old) != 1: raise MicroPolicyError("edit_match_must_be_unique")
                    result = self._write(path, content.replace(old, new, 1))
                elif name == "invstbot_grep": result = self._grep(**args)
                elif name == "invstbot_bash": result = await self._bash(args["command"])
                else: result = await self._check("test" if name == "invstbot_test" else "visual_qa", args.get("assertions"))
            except (MicroPolicyError, OSError) as exc:
                reason = str(exc) if isinstance(exc, MicroPolicyError) else "workspace_io_failed"
                result = {"ok": False, "error": "操作未通过微投研安全检查", "policy_reason": reason}
            await self._audit(name, args, result)
            return result
