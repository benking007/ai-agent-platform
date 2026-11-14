#!/usr/bin/env python3
"""Fail if the open-source tree leaks private code, names or secrets.

Rules:
1. Each package imports only the standard library and its declared layers:
   contracts → (nothing); toolbus → contracts; harness → contracts, toolbus,
   httpx (optional); selfhost → the three packages plus its declared deps.
2. No reference to private systems or vendors (product backends, internal
   data sources, third-party connector catalogs).
3. No credential-shaped strings, except obviously fake ones inside tests/.
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

ALLOWED_IMPORTS: dict[str, set[str]] = {
    "packages/invstbot-contracts": {"invstbot_contracts"},
    "packages/invstbot-toolbus": {"invstbot_toolbus", "invstbot_contracts"},
    "packages/invstbot-harness": {"invstbot_harness", "invstbot_contracts", "invstbot_toolbus", "httpx"},
    "selfhost": {
        "invstbot_selfhost", "invstbot_contracts", "invstbot_toolbus", "invstbot_harness",
        "fastapi", "starlette", "pydantic", "uvicorn", "sqlalchemy", "cryptography", "httpx",
    },
}
TEST_ONLY_IMPORTS = {"pytest", "httpx", "fastapi"}

# Spelled in pieces so this file does not trip its own scan.
FORBIDDEN_NAMES = [
    "my" + "fund", "my" + "bot", "i" + "fund", "fin_" + "data", "find" + "ata_http",
    "com" + "posio", "pipe" + "dream", "麦" + "复", "invstbot" + ".com",
]
FORBIDDEN_RE = re.compile("|".join(re.escape(name) for name in FORBIDDEN_NAMES), re.IGNORECASE)

SECRET_PATTERNS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{36}\b"),
    re.compile(r"\bxox[abpr]-[0-9]{6,}-[A-Za-z0-9-]+"),
]
TEST_FAKE_SECRET = re.compile(r"\bsk-[A-Za-z0-9_-]{20,}")

SKIP_DIRS = {"__pycache__", ".pytest_cache", ".venv", "node_modules", "build", "dist"}
TEXT_SUFFIXES = {".py", ".md", ".toml", ".json", ".html", ".yml", ".yaml", ".txt", ".example", ".sh", ""}


def iter_files(root: Path):
    for path in sorted(root.rglob("*")):
        rel = path.relative_to(root)
        if path.is_dir() or any(part in SKIP_DIRS or part.endswith(".egg-info") for part in rel.parts):
            continue
        if path.suffix in TEXT_SUFFIXES or path.name in {"Dockerfile", "LICENSE", "NOTICE"}:
            yield path, rel


def layer_of(rel: Path) -> str | None:
    text = rel.as_posix()
    for layer in ALLOWED_IMPORTS:
        if text.startswith(layer + "/"):
            return layer
    return None


def imported_roots(source: str) -> set[str]:
    roots: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            roots.add(node.module.split(".")[0])
    return roots


def find_problems(root: Path = ROOT) -> list[str]:
    problems: list[str] = []
    stdlib = set(sys.stdlib_module_names)
    self_path = Path(__file__).resolve()
    for path, rel in iter_files(root):
        text = path.read_text(encoding="utf-8", errors="replace")
        in_tests = "tests" in rel.parts
        if path.resolve() != self_path:
            for match in FORBIDDEN_RE.finditer(text):
                line = text.count("\n", 0, match.start()) + 1
                problems.append(f"{rel}:{line}: private name {match.group(0)!r}")
        for pattern in SECRET_PATTERNS:
            if pattern.search(text):
                problems.append(f"{rel}: credential-shaped string ({pattern.pattern})")
        if not in_tests and TEST_FAKE_SECRET.search(text):
            problems.append(f"{rel}: API-key-shaped string outside tests/")
        layer = layer_of(rel)
        if path.suffix == ".py" and layer:
            allowed = ALLOWED_IMPORTS[layer] | stdlib | (TEST_ONLY_IMPORTS if in_tests else set())
            for module in sorted(imported_roots(text) - allowed):
                problems.append(f"{rel}: imports {module!r}, outside the {layer} boundary")
    return problems


def main() -> int:
    problems = find_problems(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT)
    for problem in problems:
        print(problem, file=sys.stderr)
    if problems:
        print(f"open-source boundary check failed: {len(problems)} problem(s)", file=sys.stderr)
        return 1
    print("open-source boundary check passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
