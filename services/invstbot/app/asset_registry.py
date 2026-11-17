"""Versioned asset, identity, and analysis-guide registry.

Business classifications live in ``asset_registry.v1.json``.  This module is
the only code-level parser: callers ask it to resolve asset types, references,
guide files, and explicit fallback semantics without maintaining local regexes
or asset-name collections.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

DEFAULT_REGISTRY_PATH = (
    Path(__file__).resolve().parent.parent / "asset_registry.v1.json"
)
REGISTRY_PATH_ENV = "MYFUND_ASSET_REGISTRY_PATH"


@dataclass(frozen=True)
class AssetReference:
    """One registry-resolved security reference."""

    raw: str
    asset_type: str
    market: str
    code: str
    canonical: str
    rule_id: str
    outputs: dict[str, str]
    search_path: str | None = None

    def output(self, name: str, default: str = "") -> str:
        return self.outputs.get(str(name or "").strip(), default)


@dataclass(frozen=True)
class LocatedAssetReference:
    """A resolved reference together with its location in request text."""

    start: int
    end: int
    reference: AssetReference


class AssetRegistry:
    """Validated runtime view of the versioned JSON manifest."""

    def __init__(self, payload: dict[str, Any], *, source: Path):
        schema_version = payload.get("schema_version")
        if schema_version != 1:
            raise ValueError(f"unsupported asset registry schema: {schema_version!r}")
        raw_types = payload.get("asset_types")
        raw_rules = payload.get("reference_rules")
        if not isinstance(raw_types, list) or not isinstance(raw_rules, list):
            raise ValueError("asset registry requires asset_types and reference_rules")

        self.source = source
        self.schema_version = schema_version
        self.registry_version = str(payload.get("registry_version") or "")
        self._types: dict[str, dict[str, Any]] = {}
        self._type_order: dict[str, int] = {}
        self._recognition_patterns: dict[str, tuple[re.Pattern[str], ...]] = {}
        for order, item in enumerate(raw_types):
            if not isinstance(item, dict):
                raise ValueError("asset type entries must be objects")
            name = str(item.get("name") or "").strip().lower()
            if not name or name in self._types:
                raise ValueError(f"invalid or duplicate asset type: {name!r}")
            guide = item.get("guide")
            recognition = item.get("recognition")
            if not isinstance(guide, dict) or not isinstance(recognition, dict):
                raise ValueError(
                    f"asset type {name!r} lacks guide/recognition metadata"
                )
            status = str(guide.get("status") or "")
            if status not in {"guide", "generic_fallback"}:
                raise ValueError(f"asset type {name!r} has invalid guide status")
            if status == "guide" and not str(guide.get("file") or "").strip():
                raise ValueError(f"asset type {name!r} lacks guide file")
            if (
                status == "generic_fallback"
                and not str(guide.get("reason") or "").strip()
            ):
                raise ValueError(f"asset type {name!r} lacks fallback reason")
            keywords = recognition.get("keywords") or []
            patterns = recognition.get("patterns") or []
            if not isinstance(keywords, list) or not isinstance(patterns, list):
                raise ValueError(f"asset type {name!r} recognition must use arrays")
            compiled: list[re.Pattern[str]] = []
            clean_keywords = [str(value) for value in keywords if str(value)]
            if clean_keywords:
                compiled.append(
                    re.compile(
                        "|".join(
                            re.escape(value)
                            for value in sorted(clean_keywords, key=len, reverse=True)
                        ),
                        re.IGNORECASE,
                    )
                )
            compiled.extend(
                re.compile(str(pattern), re.IGNORECASE)
                for pattern in patterns
                if str(pattern)
            )
            self._types[name] = dict(item)
            self._type_order[name] = order
            self._recognition_patterns[name] = tuple(compiled)

        fallbacks = payload.get("fallbacks") or {}
        if not isinstance(fallbacks, dict):
            raise ValueError("asset registry fallbacks must be an object")
        self._fallbacks = {
            str(key): str(value).strip().lower()
            for key, value in fallbacks.items()
            if str(key) and str(value).strip()
        }
        for purpose, asset_type in self._fallbacks.items():
            if asset_type not in self._types:
                raise ValueError(
                    f"asset registry fallback {purpose!r} references {asset_type!r}"
                )

        rules: list[tuple[int, int, dict[str, Any], re.Pattern[str]]] = []
        for order, item in enumerate(raw_rules):
            if not isinstance(item, dict):
                raise ValueError("reference rule entries must be objects")
            rule_id = str(item.get("id") or "").strip()
            asset_type = str(item.get("asset_type") or "").strip().lower()
            pattern = str(item.get("pattern") or "")
            if not rule_id or asset_type not in self._types or not pattern:
                raise ValueError(f"invalid reference rule: {rule_id!r}")
            rules.append(
                (
                    -int(item.get("priority") or 0),
                    order,
                    dict(item),
                    re.compile(pattern, re.IGNORECASE),
                )
            )
        self._reference_rules = tuple(sorted(rules))

    @classmethod
    def from_path(cls, path: str | Path) -> AssetRegistry:
        source = Path(path).expanduser().resolve()
        payload = json.loads(source.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError("asset registry root must be an object")
        return cls(payload, source=source)

    @property
    def asset_types(self) -> tuple[str, ...]:
        return tuple(self._types)

    @property
    def guide_types(self) -> tuple[str, ...]:
        return tuple(
            name
            for name, item in self._types.items()
            if item["guide"].get("status") == "guide"
        )

    def fallback_type(self, purpose: str) -> str | None:
        return self._fallbacks.get(str(purpose or ""))

    def guide_registration(self, asset_type: str) -> dict[str, str]:
        name = str(asset_type or "").strip().lower()
        item = self._types.get(name)
        if item is None:
            return {
                "asset_type": name,
                "status": "generic_fallback",
                "reason": "asset_type_not_configured",
            }
        guide = item["guide"]
        result = {
            "asset_type": name,
            "status": str(guide.get("status") or "generic_fallback"),
            "reason": str(guide.get("reason") or ""),
        }
        filename = str(guide.get("file") or "").strip()
        if filename:
            result["file"] = filename
        return result

    def type_label(self, asset_type: str) -> str:
        item = self._types.get(str(asset_type or "").strip().lower())
        if not item:
            return ""
        return str(item.get("label") or "").strip()

    def guide_files(self) -> dict[str, str]:
        return {
            name: str(item["guide"]["file"])
            for name, item in self._types.items()
            if item["guide"].get("status") == "guide"
        }

    def planning_registration(self, asset_type: str) -> dict[str, Any]:
        item = self._types.get(str(asset_type or "").strip().lower())
        planning = item.get("planning") if item is not None else None
        return dict(planning) if isinstance(planning, dict) else {}

    def guide_prompt_catalog(self) -> list[dict[str, str]]:
        return [
            {
                "name": name,
                "label": str(item.get("label") or name),
            }
            for name, item in self._types.items()
            if item["guide"].get("status") == "guide"
        ]

    def resolve_types(
        self, request_text: str, symbols: list[str] | tuple[str, ...] | None = None
    ) -> tuple[str, ...]:
        text = " ".join(str(request_text or "").split())
        matches: list[tuple[int, int, str]] = []
        for name, patterns in self._recognition_patterns.items():
            for pattern in patterns:
                match = pattern.search(text)
                if match is not None:
                    matches.append((match.start(), self._type_order[name], name))
                    break
        resolved = [name for _start, _order, name in sorted(matches)]
        if symbols and not resolved:
            for raw in symbols:
                reference = self.resolve_reference(str(raw))
                if reference is not None:
                    resolved.append(reference.asset_type)
        return tuple(dict.fromkeys(resolved))

    def guide_keyword_hits(
        self, request_text: str
    ) -> tuple[tuple[str, int, str], ...]:
        """已登记 guide 的字面关键词命中，形如 ``(guide_type, start, keyword)``。

        每个类型只保留最早且最长的关键词。结果按出现位置、更长关键词、
        registry 顺序排列，供框架选择，不替代 ``resolve_types``。
        """

        folded = str(request_text or "").casefold()
        hits: list[tuple[int, int, int, str, str]] = []
        for name in self.guide_types:
            keywords = self._types[name]["recognition"].get("keywords") or []
            best: tuple[int, str] | None = None
            for raw in keywords:
                keyword = str(raw or "").strip()
                if not keyword:
                    continue
                index = folded.find(keyword.casefold())
                if index < 0:
                    continue
                if best is None or index < best[0] or (
                    index == best[0] and len(keyword) > len(best[1])
                ):
                    best = (index, keyword)
            if best is not None:
                hits.append(
                    (best[0], -len(best[1]), self._type_order[name], name, best[1])
                )
        hits.sort()
        return tuple(
            (name, start, keyword) for start, _length, _order, name, keyword in hits
        )

    def find_type_mentions(self, request_text: str) -> tuple[str, ...]:
        """Return exact manifest-recognized asset/indicator terms in text order."""

        text = str(request_text or "")
        matches: list[tuple[int, int, int, int, str]] = []
        for name, patterns in self._recognition_patterns.items():
            for pattern in patterns:
                for match in pattern.finditer(text):
                    matches.append(
                        (
                            match.start(),
                            -len(match.group(0)),
                            match.end(),
                            self._type_order[name],
                            match.group(0),
                        )
                    )
        ordered: list[str] = []
        occupied: list[tuple[int, int]] = []
        for start, _length, end, _order, value in sorted(matches):
            overlaps = any(
                start < prior_end and end > prior_start
                for prior_start, prior_end in occupied
            )
            if overlaps:
                continue
            occupied.append((start, end))
            ordered.append(value)
        return tuple(dict.fromkeys(ordered))

    @staticmethod
    def _code_from_match(match: re.Match[str], rule: dict[str, Any]) -> str:
        groups = rule.get("code_groups") or ["code"]
        for group in groups:
            value = match.groupdict().get(str(group))
            if value:
                return str(value)
        if match.groups():
            return str(next((value for value in match.groups() if value), ""))
        return match.group(0)

    def resolve_reference(
        self,
        raw: str,
        *,
        asset_type: str | None = None,
        market: str | None = None,
    ) -> AssetReference | None:
        value = str(raw or "").strip()
        expected_type = str(asset_type or "").strip().lower()
        expected_market = str(market or "").strip().upper()
        if not value:
            return None
        if not expected_type:
            detected_types = self.resolve_types(value)
            if detected_types:
                expected_type = detected_types[0]
        for _priority, _order, rule, pattern in self._reference_rules:
            rule_type = str(rule["asset_type"]).lower()
            rule_market = str(rule.get("market") or "").upper()
            if expected_type and rule_type != expected_type:
                continue
            if expected_market and rule_market != expected_market:
                continue
            if not expected_type and rule.get("auto_detect") is False:
                continue
            match = pattern.fullmatch(value)
            if match is None:
                continue
            code = self._code_from_match(match, rule)
            width = int(rule.get("code_width") or 0)
            if width:
                code = code.zfill(width)
            if str(rule.get("code_case") or "").lower() == "upper":
                code = code.upper()
            outputs = {
                str(name): str(template).format(code=code)
                for name, template in (rule.get("outputs") or {}).items()
            }
            canonical = outputs.get("canonical", code)
            return AssetReference(
                raw=value,
                asset_type=rule_type,
                market=rule_market,
                code=code,
                canonical=canonical,
                rule_id=str(rule["id"]),
                outputs=outputs,
                search_path=(
                    str(rule.get("search_path")) if rule.get("search_path") else None
                ),
            )
        return None

    def find_references(self, text: str) -> tuple[LocatedAssetReference, ...]:
        value = str(text or "")
        candidates: list[LocatedAssetReference] = []
        occupied: list[tuple[int, int]] = []
        for name, patterns in self._recognition_patterns.items():
            for pattern in patterns:
                for match in pattern.finditer(value):
                    reference = self.resolve_reference(match.group(0), asset_type=name)
                    if reference is None:
                        continue
                    span = match.span()
                    if any(
                        span[0] < end and span[1] > start for start, end in occupied
                    ):
                        continue
                    occupied.append(span)
                    candidates.append(
                        LocatedAssetReference(
                            start=span[0], end=span[1], reference=reference
                        )
                    )
        return tuple(sorted(candidates, key=lambda item: (item.start, item.end)))


def _registry_path() -> Path:
    configured = os.environ.get(REGISTRY_PATH_ENV)
    return (
        Path(configured).expanduser().resolve() if configured else DEFAULT_REGISTRY_PATH
    )


@lru_cache(maxsize=8)
def _load_registry(path: str, mtime_ns: int, size: int) -> AssetRegistry:
    _ = (mtime_ns, size)
    return AssetRegistry.from_path(path)


def get_asset_registry() -> AssetRegistry:
    path = _registry_path()
    stat = path.stat()
    return _load_registry(str(path), stat.st_mtime_ns, stat.st_size)


def configured_guides() -> dict[str, str]:
    return get_asset_registry().guide_files()


def configured_guide_types() -> tuple[str, ...]:
    return get_asset_registry().guide_types


def resolve_asset_types(
    request_text: str, symbols: list[str] | tuple[str, ...] | None = None
) -> tuple[str, ...]:
    return get_asset_registry().resolve_types(request_text, symbols)


def resolve_asset_reference(
    raw: str, *, asset_type: str | None = None, market: str | None = None
) -> AssetReference | None:
    return get_asset_registry().resolve_reference(
        raw, asset_type=asset_type, market=market
    )
