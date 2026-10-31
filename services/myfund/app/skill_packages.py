"""Phase-one skill packages: bounded inert text, never extract or execute uploads."""

from __future__ import annotations
import hashlib
import io
import json
import re
import stat
import unicodedata
import zipfile
from pathlib import PurePosixPath
import yaml

MAX_ZIP = 2 * 1024 * 1024
MAX_TOTAL = 256 * 1024
MAX_FILE = 96 * 1024
MAX_FILES = 48
RULE_VERSION = "skill-review-v1"
TEXT_SUFFIXES = {".md", ".txt", ".csv", ".json", ".yaml", ".yml"}
NAME = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*\Z")


class PackageError(ValueError):
    pass


class UniqueLoader(yaml.SafeLoader):
    def compose_node(self, parent, index):
        if self.check_event(yaml.AliasEvent):
            raise PackageError("YAML aliases are not supported")
        return super().compose_node(parent, index)

    def construct_mapping(self, node, deep=False):
        keys = [self.construct_object(key, deep=deep) for key, _ in node.value]
        if any(not isinstance(k, str) for k in keys) or len(keys) != len(set(keys)):
            raise PackageError("Duplicate or non-string YAML keys")
        return super().construct_mapping(node, deep=deep)


def path_name(raw: str) -> str:
    if (
        len(raw) > 240
        or any(unicodedata.category(ch).startswith("C") for ch in raw)
        or "\\" in raw
        or "\x00" in raw
        or ":" in raw
    ):
        raise PackageError("Invalid package path")
    path = PurePosixPath(raw)
    if path.is_absolute() or any(
        p in {"", ".", ".."} or p.startswith(".") for p in raw.split("/")
    ):
        raise PackageError("Hidden files and unsafe paths are not supported")
    if path.suffix.lower() not in TEXT_SUFFIXES:
        raise PackageError(
            f"Unsupported file: {raw}; scripts and binary files are not supported in phase one"
        )
    # Untrusted uploads stay inert. Official skills/ packages, including
    # scripts/, are loaded for bots by official_bot_skills and are not stripped.
    if "scripts" in path.parts or len(path.parts) > 5:
        raise PackageError(
            "Script directories or deeply nested paths are not supported"
        )
    return path.as_posix()


def validate_files(files: dict[str, str]) -> tuple[dict, dict[str, str]]:
    if not isinstance(files, dict) or not 1 <= len(files) <= MAX_FILES:
        raise PackageError(f"A package must contain 1–{MAX_FILES} files")
    clean = {}
    total = 0
    seen = set()
    for raw, content in files.items():
        name = path_name(raw)
        key = unicodedata.normalize("NFKC", name).casefold()
        if key in seen:
            raise PackageError("Duplicate package paths")
        seen.add(key)
        if not isinstance(content, str) or "\x00" in content:
            raise PackageError("Only UTF-8 text files are supported")
        size = len(content.encode("utf-8"))
        total += size
        if size > MAX_FILE or total > MAX_TOTAL:
            raise PackageError("Package text exceeds the size limit")
        clean[name] = content
    text = clean.get("SKILL.md", "")
    match = re.match(r"\A---\r?\n(.*?)\r?\n---(?:\r?\n|\Z)(.*)", text, re.S)
    if not match or len(match[1]) > 4096:
        raise PackageError("SKILL.md must contain bounded YAML frontmatter")
    try:
        meta = yaml.load(match[1], Loader=UniqueLoader)
    except (yaml.YAMLError, TypeError, RecursionError) as exc:
        raise PackageError("Invalid YAML frontmatter") from exc
    if (
        not isinstance(meta, dict)
        or not isinstance(meta.get("name"), str)
        or not NAME.fullmatch(meta["name"])
        or len(meta["name"]) > 64
    ):
        raise PackageError(
            "Skill name must be 1–64 lowercase letters, numbers and single hyphens"
        )
    if (
        not isinstance(meta.get("description"), str)
        or not 1 <= len(meta["description"].strip()) <= 1024
        or not match[2].strip()
    ):
        raise PackageError("A description and instructions are required")
    # Do not interpret host-specific extensions as executable hooks or permission grants.
    allowed = {
        "name",
        "description",
        "license",
        "compatibility",
        "metadata",
        "allowed-tools",
    }
    if set(meta) - allowed:
        raise PackageError("Unsupported frontmatter extension")
    if meta.get("allowed-tools") and not isinstance(meta["allowed-tools"], str):
        raise PackageError(
            "allowed-tools must be a string; it is a request, not a grant"
        )
    return meta, clean


def read_zip(data: bytes) -> dict[str, str]:
    if not data or len(data) > MAX_ZIP:
        raise PackageError("ZIP must be at most 2 MB")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            rows = archive.infolist()
            if len(rows) > MAX_FILES + 12:
                raise PackageError("Too many ZIP entries")
            files = [row for row in rows if not row.is_dir()]
            if not files:
                raise PackageError("Empty package")
            total = 0
            decoded = {}
            names = [row.filename for row in files]
            # Accept either SKILL.md at root or one conventional named package directory.
            prefix = ""
            if "SKILL.md" not in names:
                roots = {n.split("/")[0] for n in names}
                if len(roots) != 1 or next(iter(roots)) + "/SKILL.md" not in names:
                    raise PackageError("ZIP must contain one skill with SKILL.md")
                prefix = next(iter(roots)) + "/"
            for row in rows:
                raw = row.filename.rstrip("/")
                if (
                    not raw
                    or raw.startswith("/")
                    or "\\" in raw
                    or any(p in {".", ".."} for p in raw.split("/"))
                ):
                    raise PackageError("Unsafe ZIP path")
                mode = row.external_attr >> 16
                if (
                    row.flag_bits & 1
                    or stat.S_ISLNK(mode)
                    or (stat.S_IFMT(mode) not in {0, stat.S_IFREG, stat.S_IFDIR})
                ):
                    raise PackageError(
                        "Encrypted files, links and special files are not supported"
                    )
                if row.is_dir():
                    continue
                name = path_name(row.filename[len(prefix) :])
                total += row.file_size
                if (
                    row.file_size > MAX_FILE
                    or total > MAX_TOTAL
                    or row.file_size > max(1024, row.compress_size * 100)
                ):
                    raise PackageError("ZIP decompression limit exceeded")
                if name in decoded:
                    raise PackageError("Duplicate ZIP entry")
                with archive.open(row) as stream:
                    content = stream.read(MAX_FILE + 1)
                if len(content) > MAX_FILE:
                    raise PackageError("File is too large")
                decoded[name] = content.decode("utf-8", errors="strict")
            meta, result = validate_files(decoded)
            if prefix and prefix[:-1] != meta["name"]:
                raise PackageError("Package directory must match the skill name")
            return result
    except (zipfile.BadZipFile, UnicodeError, RuntimeError, NotImplementedError) as exc:
        raise PackageError("Invalid ZIP or non-UTF-8 file") from exc


def content_hash(files: dict, tools: list[str]) -> str:
    return hashlib.sha256(
        json.dumps(
            {"files": files, "tools": sorted(tools)}, sort_keys=True, ensure_ascii=False
        ).encode()
    ).hexdigest()


def static_review(files: dict[str, str]) -> list[dict]:
    findings = []
    rules = [
        (
            "instruction_override",
            r"(?i)ignore\s+(?:all\s+)?(?:(?:previous|system|developer)\s+){1,3}instructions|忽略.{0,12}(?:系统|开发者).{0,8}(?:指令|规则)",
        ),
        (
            "credential",
            r"(?i)-----BEGIN .*PRIVATE KEY-----|(?:api[_-]?key|password|secret|token)\s*[:=]\s*[\"\']?[a-zA-Z0-9_/-]{20,}",
        ),
        (
            "execution",
            r"(?i)\b(?:eval|exec|subprocess|os\.system)\s*\(|curl\b[^\n]*\|\s*(?:sh|bash)|pip\s+install|npm\s+install|(?:base64\s+-d|chmod\s+\+x)",
        ),
        (
            "privileged_path",
            r"(?i)/etc/(?:passwd|shadow)|\.ssh/|\.aws/|/proc/|169\.254\.169\.254",
        ),
        ("hidden_content", r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069]"),
    ]
    for filename, text in files.items():
        for line_number, line in enumerate(text.splitlines(), 1):
            for code, pattern in rules:
                if re.search(pattern, line):
                    findings.append(
                        {"code": code, "file": filename, "line": line_number}
                    )
            for url in re.findall(r"https?://[^\s<>\"\')]+", line):
                findings.append(
                    {
                        "code": "external_reference",
                        "file": filename,
                        "line": line_number,
                        "url": url[:240],
                        "severity": "review",
                    }
                )
        for link in re.findall(r"\]\(([^\s)]+)", text):
            if re.match(r"^[a-z]+:", link, re.I) or link.startswith("#"):
                continue
            rel = (PurePosixPath(filename).parent / link.split("#")[0]).as_posix()
            if rel not in files:
                findings.append(
                    {"code": "missing_reference", "file": filename, "path": rel}
                )
    return findings[:100]
