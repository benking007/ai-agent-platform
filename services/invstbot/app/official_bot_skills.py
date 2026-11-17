"""Official filesystem skills for every bot.

Skills under ``services/invstbot/skills/`` are visible to all bots without a
per-bot allowlist or a shared-registry import. A skill is withheld only when
its directory name or frontmatter name is listed in the deny-list.

``scripts/`` (and other helper text such as ``.py``) stays in the package.
Untrusted ZIP uploads still go through ``skill_packages`` and do not accept
scripts; this module only reads the trusted official tree.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

log = logging.getLogger(__name__)

_SERVICE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_DENYLIST = _SERVICE_DIR / "config" / "bot_skill_denylist.txt"
DENYLIST_ENV = "MYFUND_BOT_SKILL_DENYLIST"
SKILLS_DIR_ENV = "MYFUND_OFFICIAL_SKILLS_DIR"

# Readable helpers shipped with official skills. Hidden files, config.txt and
# .env stay out of the model context.
_TEXT_SUFFIXES = {
    ".md",
    ".markdown",
    ".txt",
    ".csv",
    ".json",
    ".yaml",
    ".yml",
    ".py",
    ".sh",
}
_SKIP_DIRS = frozenset({"__pycache__", ".git"})
_SKIP_FILES = frozenset({"config.txt", ".env"})
_MAX_FILE_BYTES = 512 * 1024
_MAX_FILES = 64
_MAX_ID_LEN = 36


def skills_root() -> Path:
    override = os.environ.get(SKILLS_DIR_ENV, "").strip()
    if override:
        return Path(override)
    return _SERVICE_DIR / "skills"


def denylist_path() -> Path:
    """Path of the bot skill deny-list.

    Override with ``MYFUND_BOT_SKILL_DENYLIST`` (file path). A missing file
    denies nothing. One skill name per line; ``#`` starts a comment.
    """
    override = os.environ.get(DENYLIST_ENV, "").strip()
    if override:
        return Path(override)
    return DEFAULT_DENYLIST


def load_denylist(path: Path | None = None) -> tuple[frozenset[str], bool]:
    """Return ``(names, unreadable)``.

    Names are casefolded. ``unreadable`` is true when the file exists but
    cannot be decoded; callers then withhold every official skill.
    """
    target = path if path is not None else denylist_path()
    if not target.exists():
        return frozenset(), False
    try:
        text = target.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        log.warning("bot skill deny-list unreadable: %s", target)
        return frozenset(), True
    names: set[str] = set()
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if line:
            names.add(line.casefold())
    return frozenset(names), False


def _frontmatter(text: str) -> dict[str, str]:
    from .agent_tools import parse_skill_frontmatter

    meta = parse_skill_frontmatter(text)
    return meta if isinstance(meta, dict) else {}


def _has_scripts(skill_dir: Path) -> bool:
    scripts = skill_dir / "scripts"
    if not scripts.is_dir() or scripts.is_symlink():
        return False
    try:
        for child in scripts.rglob("*"):
            if child.is_symlink():
                continue
            if child.is_file():
                return True
    except OSError:
        return False
    return False


def _skill_dirs(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    found: list[Path] = []
    try:
        children = sorted(root.iterdir(), key=lambda path: path.name.lower())
    except OSError:
        log.warning("official skills directory unreadable: %s", root)
        return []
    for child in children:
        name = child.name
        if (
            not child.is_dir()
            or child.is_symlink()
            or name.startswith(".")
            or name in _SKIP_DIRS
            or len(name) > _MAX_ID_LEN
            or any(ch in name for ch in "/\\")
        ):
            continue
        skill_md = child / "SKILL.md"
        if skill_md.is_symlink() or not skill_md.is_file():
            continue
        found.append(child)
    return found


def _describe(skill_dir: Path, denied: frozenset[str]) -> dict | None:
    try:
        text = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None
    meta = _frontmatter(text)
    name = (meta.get("name") or skill_dir.name).strip() or skill_dir.name
    description = (meta.get("description") or "").strip()
    blocked = (
        skill_dir.name.casefold() in denied or name.casefold() in denied
    )
    return {
        "id": skill_dir.name,
        "name": name,
        "description": description,
        "has_scripts": _has_scripts(skill_dir),
        "bot_blocked": blocked,
    }


def iter_official_skills(
    *, skills_dir: Path | None = None, denylist: Path | None = None
) -> tuple[list[dict], frozenset[str], bool]:
    """Scan the official tree.

    Returns ``(records, suppressed_names, deny_unreadable)``. ``records``
    includes denied skills (``bot_blocked`` set). ``suppressed_names`` is the
    casefolded set of official ids, frontmatter names and deny-list entries.
    Shared registry rows with those names must not bypass this policy.
    """
    denied, unreadable = load_denylist(denylist)
    root = (skills_dir if skills_dir is not None else skills_root()).resolve()
    records: list[dict] = []
    suppressed: set[str] = set(denied)
    for skill_dir in _skill_dirs(root):
        described = _describe(skill_dir, denied if not unreadable else frozenset())
        if described is None:
            continue
        if unreadable:
            described["bot_blocked"] = True
        suppressed.add(described["id"].casefold())
        suppressed.add(described["name"].casefold())
        records.append(described)
    return records, frozenset(suppressed), unreadable


def visible_official_rows(
    *, skills_dir: Path | None = None, denylist: Path | None = None
) -> tuple[list[dict], frozenset[str]]:
    """Catalog rows for bots, plus names that hide legacy registry copies."""
    records, suppressed, _unreadable = iter_official_skills(
        skills_dir=skills_dir, denylist=denylist
    )
    rows = []
    for record in records:
        if record["bot_blocked"]:
            continue
        rows.append(
            {
                "id": record["id"],
                "scope": "official",
                "name": record["name"],
                "description": record["description"],
                "source": "official",
                "active_version": "official",
                "enabled": 1,
                "files_json": None,
                "tools_json": "[]",
                "content_hash": "",
                "status": "passed",
                "has_scripts": record["has_scripts"],
            }
        )
    return rows, suppressed


def official_record(
    name: str, *, skills_dir: Path | None = None, denylist: Path | None = None
) -> dict | None:
    raw = (name or "").strip()
    if not raw or any(ch in raw for ch in "/\\") or ".." in raw:
        return None
    records, _suppressed, _unreadable = iter_official_skills(
        skills_dir=skills_dir, denylist=denylist
    )
    folded = raw.casefold()
    exact = [
        row
        for row in records
        if row["id"] == raw or row["name"] == raw or row["id"].casefold() == folded
    ]
    if len(exact) == 1:
        return exact[0]
    folded_hits = [
        row
        for row in records
        if row["id"].casefold() == folded or row["name"].casefold() == folded
    ]
    if len(folded_hits) == 1:
        return folded_hits[0]
    return None


def _safe_skill_dir(skill_id: str, root: Path) -> Path | None:
    if (
        not skill_id
        or skill_id != Path(skill_id).name
        or skill_id.startswith(".")
        or ".." in skill_id
    ):
        return None
    try:
        base = root.resolve()
        skill_dir = (base / skill_id).resolve()
        skill_dir.relative_to(base)
    except (OSError, ValueError):
        return None
    if skill_dir.parent != base or not skill_dir.is_dir() or skill_dir.is_symlink():
        return None
    skill_md = skill_dir / "SKILL.md"
    if skill_md.is_symlink() or not skill_md.is_file():
        return None
    return skill_dir


def read_official_files(
    skill_id: str, *, skills_dir: Path | None = None, denylist: Path | None = None
) -> dict[str, str] | None:
    """Load SKILL.md and text helpers, including ``scripts/``.

    Returns None when the skill is missing or deny-listed. Presence of
    ``scripts/`` does not exclude the skill and those files are not stripped.
    """
    record = official_record(skill_id, skills_dir=skills_dir, denylist=denylist)
    if record is None or record["bot_blocked"]:
        return None
    root = skills_dir if skills_dir is not None else skills_root()
    skill_dir = _safe_skill_dir(record["id"], root)
    if skill_dir is None:
        return None
    files: dict[str, str] = {}
    try:
        paths = sorted(skill_dir.rglob("*"), key=lambda path: path.as_posix())
    except OSError:
        return None
    for path in paths:
        if len(files) >= _MAX_FILES:
            break
        if path.is_symlink() or not path.is_file():
            continue
        try:
            rel = path.resolve().relative_to(skill_dir.resolve()).as_posix()
        except (OSError, ValueError):
            continue
        parts = rel.split("/")
        if any(part in _SKIP_DIRS or part.startswith(".") for part in parts):
            continue
        if path.name in _SKIP_FILES:
            continue
        if path.suffix.lower() not in _TEXT_SUFFIXES:
            continue
        try:
            data = path.read_bytes()
        except OSError:
            continue
        if len(data) > _MAX_FILE_BYTES or b"\x00" in data:
            continue
        try:
            files[rel] = data.decode("utf-8")
        except UnicodeError:
            continue
    if "SKILL.md" not in files:
        return None
    return files
