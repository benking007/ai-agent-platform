"""Canonical security identity resolution backed by a versioned manifest.

The resolver deliberately has no database dependency.  Callers that already own a
database connection can pass catalog/watchlist rows through ``records``; this keeps
the precedence chain deterministic without opening hidden connections or writing
to an asset store.
"""

from __future__ import annotations

import json
import logging
import os
import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

DEFAULT_IDENTITY_PATH = (
    Path(__file__).resolve().parent.parent / "asset_identity.v1.json"
)
IDENTITY_PATH_ENV = "MYFUND_ASSET_IDENTITY_PATH"

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class AssetIdentity:
    """One unambiguous listing identity."""

    market: str
    exchange: str
    asset_kind: str
    listing_type: str
    normalized_code: str
    rule_id: str
    source: str
    identifiers: Mapping[str, str] = field(default_factory=dict)
    name: str = ""
    search_path: str | None = None
    market_label: str = ""

    @property
    def venue(self) -> str:
        """Venue alias for callers that use exchange/venue terminology."""
        return self.exchange

    def output(self, name: str, default: str = "") -> str:
        return str(self.identifiers.get(str(name or "").strip(), default))

    def as_dict(self) -> dict[str, Any]:
        return {
            "market": self.market,
            "exchange": self.exchange,
            "venue": self.exchange,
            "asset_kind": self.asset_kind,
            "listing_type": self.listing_type,
            "normalized_code": self.normalized_code,
            "market_label": self.market_label,
        }


@dataclass(frozen=True)
class AssetIdentityResolution:
    """Resolution result, including ambiguity instead of silently picking one."""

    raw_symbol: str
    normalized_input: str
    identity: AssetIdentity | None
    candidates: tuple[AssetIdentity, ...]
    ambiguous: bool = False
    reason: str = ""

    @property
    def resolved(self) -> bool:
        return self.identity is not None and not self.ambiguous

    @property
    def market(self) -> str | None:
        return self.identity.market if self.resolved else None

    @property
    def exchange(self) -> str | None:
        return self.identity.exchange if self.resolved else None

    @property
    def venue(self) -> str | None:
        return self.exchange

    @property
    def asset_kind(self) -> str | None:
        return self.identity.asset_kind if self.resolved else None

    @property
    def listing_type(self) -> str | None:
        return self.identity.listing_type if self.resolved else None

    @property
    def normalized_code(self) -> str:
        return self.identity.normalized_code if self.resolved else ""

    @property
    def source(self) -> str:
        return self.identity.source if self.resolved else self.reason

    def output(self, name: str, default: str = "") -> str:
        if not self.resolved:
            return default
        return self.identity.output(name, default)

    def as_dict(self) -> dict[str, Any]:
        return {
            "market": self.market,
            "exchange": self.exchange,
            "venue": self.venue,
            "asset_kind": self.asset_kind,
            "listing_type": self.listing_type,
            "normalized_code": self.normalized_code,
            "ambiguous": self.ambiguous,
            "candidates": [candidate.as_dict() for candidate in self.candidates],
            "reason": self.reason,
        }


class AssetIdentityResolver:
    """Resolve declarations, explicit forms, directory rows, then fallback rules."""

    def __init__(self, payload: Mapping[str, Any], *, source: Path):
        if payload.get("schema_version") != 1:
            raise ValueError(
                f"unsupported asset identity schema: {payload.get('schema_version')!r}"
            )
        rules = payload.get("rules")
        provider_formats = payload.get("provider_formats")
        if not isinstance(rules, list) or not isinstance(provider_formats, list):
            raise TypeError("asset identity manifest requires rules/provider_formats")

        self.source = source
        self.schema_version = 1
        self.registry_version = str(payload.get("registry_version") or "")
        self._market_aliases = self._aliases(payload, "market_aliases")
        self._exchange_aliases = self._aliases(payload, "exchange_aliases")
        raw_kind_aliases = payload.get("asset_kind_aliases") or {}
        if not isinstance(raw_kind_aliases, dict):
            raise TypeError("asset identity asset_kind_aliases must be an object")
        self._kind_aliases = {
            str(alias).strip().upper(): str(value).strip().lower()
            for alias, value in raw_kind_aliases.items()
            if str(alias).strip() and str(value).strip()
        }
        self._exchange_markets = {
            self._exchange_aliases.get(str(key).upper(), str(key).upper()): str(value).upper()
            for key, value in (payload.get("exchange_markets") or {}).items()
        }
        self._market_labels = {
            str(key): str(value)
            for key, value in (payload.get("market_labels") or {}).items()
        }
        self._off_exchange_market_aliases = {
            str(value).strip().upper()
            for value in (payload.get("off_exchange_market_aliases") or [])
        }
        trim = str(payload.get("trim_characters") or "")
        self._trim_characters = trim
        self._extractors = tuple(
            re.compile(str(pattern), re.IGNORECASE)
            for pattern in (payload.get("input_extractors") or [])
        )

        compiled_rules = []
        seen_rule_ids: set[str] = set()
        for order, raw_rule in enumerate(rules):
            if not isinstance(raw_rule, dict):
                raise TypeError("asset identity rules must be objects")
            rule = dict(raw_rule)
            rule_id = str(rule.get("id") or "").strip()
            tier = str(rule.get("tier") or "").strip()
            pattern = str(rule.get("pattern") or "")
            if not rule_id or rule_id in seen_rule_ids or tier not in {
                "explicit",
                "fallback",
            } or not pattern:
                raise ValueError(f"invalid asset identity rule: {rule_id!r}")
            seen_rule_ids.add(rule_id)
            compiled_rules.append(
                (
                    tier,
                    -int(rule.get("priority") or 0),
                    order,
                    rule,
                    re.compile(pattern, re.IGNORECASE),
                )
            )
        self._rules = tuple(sorted(compiled_rules, key=lambda item: (item[0], item[1], item[2])))

        compiled_formats = []
        for order, raw_format in enumerate(provider_formats):
            if not isinstance(raw_format, dict):
                raise TypeError("provider formats must be objects")
            item = dict(raw_format)
            compiled_formats.append((-int(item.get("priority") or 0), order, item))
        self._provider_formats = tuple(sorted(compiled_formats))

    @staticmethod
    def _aliases(payload: Mapping[str, Any], key: str) -> dict[str, str]:
        raw = payload.get(key) or {}
        if not isinstance(raw, dict):
            raise TypeError(f"asset identity {key} must be an object")
        return {
            str(alias).strip().upper(): str(value).strip().upper()
            for alias, value in raw.items()
            if str(alias).strip() and str(value).strip()
        }

    @classmethod
    def from_path(cls, path: str | Path) -> AssetIdentityResolver:
        source = Path(path).expanduser().resolve()
        payload = json.loads(source.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise TypeError("asset identity manifest root must be an object")
        return cls(payload, source=source)

    def normalize_market(self, value: str | None) -> str:
        raw = str(value or "").strip().upper()
        return self._market_aliases.get(raw, raw)

    def normalize_exchange(self, value: str | None) -> str:
        raw = str(value or "").strip().upper()
        return self._exchange_aliases.get(raw, raw)

    def normalize_asset_kind(self, value: str | None) -> str:
        raw = str(value or "").strip().upper()
        return self._kind_aliases.get(raw, raw.lower())

    def listing_type_for_exchange(
        self, value: str | None, *, default: str = ""
    ) -> str:
        """Map a venue declaration to listing type using manifest aliases."""
        exchange = self.normalize_exchange(value)
        if exchange == "OF":
            return "off_exchange"
        if exchange in self._exchange_markets:
            return "on_exchange"
        return default

    def _normalize_input(self, raw: str) -> str:
        value = unicodedata.normalize("NFKC", str(raw or "")).strip()
        if self._trim_characters:
            value = value.strip(self._trim_characters).strip()
        if self._matches_any_rule(value):
            return value
        found: list[str] = []
        for pattern in self._extractors:
            for match in pattern.finditer(value):
                token = match.groupdict().get("symbol") or match.group(0)
                token = token.strip(self._trim_characters).strip()
                if token and self._matches_any_rule(token):
                    found.append(token)
        unique = list(dict.fromkeys(found))
        return unique[0] if len(unique) == 1 else value

    def lookup_tokens(self, raw: str) -> tuple[str, ...]:
        """Possible catalog keys for a user-provided symbol."""
        value = self._normalize_input(str(raw or ""))
        tokens = [value, value.upper(), value.lower()]
        for _tier, _priority, _order, rule, pattern in self._rules:
            match = pattern.fullmatch(value)
            if match is None:
                continue
            code = self._code_from_match(match, rule)
            if code:
                tokens.extend((code, code.upper(), code.lower()))
        return tuple(dict.fromkeys(token for token in tokens if token))

    def resolve(
        self,
        symbol: str,
        *,
        market: str | None = None,
        exchange: str | None = None,
        asset_kind: str | None = None,
        listing_type: str | None = None,
        records: Iterable[Mapping[str, Any]] | None = None,
    ) -> AssetIdentityResolution:
        raw_symbol = str(symbol or "")
        value = self._normalize_input(raw_symbol)
        if not value:
            return AssetIdentityResolution(raw_symbol, value, None, (), reason="empty")

        hints = self._hints(market, exchange, asset_kind, listing_type)
        explicit_all = self._rule_candidates(value, "explicit", hints=None)
        explicit = self._filter_candidates(explicit_all, hints)
        if explicit:
            top_priority = max(candidate[0] for candidate in explicit)
            selected = [item for priority, item in explicit if priority == top_priority]
            return self._result(raw_symbol, value, selected, reason="explicit")
        if explicit_all and hints.has_declaration:
            return self._conflict_result(raw_symbol, value, explicit_all)

        directory_all = self._directory_candidates(value, records or ())
        directory = self._filter_candidates(directory_all, hints)
        if directory:
            return self._result(raw_symbol, value, directory, reason="directory")
        if directory_all and hints.has_declaration:
            return self._conflict_result(raw_symbol, value, directory_all)

        fallback_all = self._rule_candidates(value, "fallback", hints=hints)
        fallback = self._filter_candidates(fallback_all, hints)
        if fallback:
            top_priority = max(candidate[0] for candidate in fallback)
            selected = [item for priority, item in fallback if priority == top_priority]
            return self._result(raw_symbol, value, selected, reason="fallback")
        if fallback_all and hints.has_declaration:
            return self._conflict_result(
                raw_symbol, value, [item for _priority, item in fallback_all]
            )
        return AssetIdentityResolution(raw_symbol, value, None, (), reason="unresolved")

    def expand_candidates(
        self,
        symbol: str,
        *,
        market: str | None = None,
        exchange: str | None = None,
        asset_kind: str | None = None,
        listing_type: str | None = None,
        records: Iterable[Mapping[str, Any]] | None = None,
    ) -> tuple[AssetIdentity, ...]:
        """Return every compatible route, including lower-priority search fallbacks."""
        value = self._normalize_input(str(symbol or ""))
        if not value:
            return ()
        hints = self._hints(market, exchange, asset_kind, listing_type)
        explicit = self._filter_candidates(
            self._rule_candidates(value, "explicit", hints=None), hints
        )
        if explicit:
            top_priority = max(candidate[0] for candidate in explicit)
            return self._dedupe(
                item for priority, item in explicit if priority == top_priority
            )
        directory = self._filter_candidates(
            self._directory_candidates(value, records or ()), hints
        )
        fallback = self._filter_candidates(
            self._rule_candidates(value, "fallback", hints=hints), hints
        )
        directory_identities = [item for item in directory]
        fallback_identities = [item for _priority, item in fallback]
        return self._dedupe([*directory_identities, *fallback_identities])

    @dataclass(frozen=True)
    class _Hints:
        market: str
        exchange: str
        asset_kind: str
        listing_type: str
        has_declaration: bool

    def _hints(
        self,
        market: str | None,
        exchange: str | None,
        asset_kind: str | None,
        listing_type: str | None,
    ) -> _Hints:
        raw_market = str(market or "").strip().upper()
        raw_exchange = str(exchange or "").strip().upper()
        normalized_exchange = self.normalize_exchange(exchange)
        normalized_market = self.normalize_market(market)
        if not normalized_market and normalized_exchange:
            normalized_market = self._exchange_markets.get(normalized_exchange, "")
        normalized_listing = str(listing_type or "").strip().lower()
        if not normalized_listing and raw_market in self._off_exchange_market_aliases:
            normalized_listing = "off_exchange"
        return self._Hints(
            market=normalized_market,
            exchange=normalized_exchange,
            asset_kind=self.normalize_asset_kind(asset_kind),
            listing_type=normalized_listing,
            has_declaration=bool(
                raw_market or raw_exchange or str(asset_kind or "").strip() or normalized_listing
            ),
        )

    @staticmethod
    def _code_from_match(match: re.Match[str], rule: Mapping[str, Any]) -> str:
        groups = rule.get("code_groups") or ["code"]
        code = ""
        for group in groups:
            value = match.groupdict().get(str(group))
            if value:
                code = str(value)
                break
        if not code:
            code = str(next((value for value in match.groups() if value), match.group(0)))
        width = int(rule.get("code_width") or 0)
        if width:
            code = code.zfill(width)
        if str(rule.get("code_case") or "").lower() == "upper":
            code = code.upper()
        return code

    def _matches_any_rule(self, value: str) -> bool:
        return any(pattern.fullmatch(value) for *_head, pattern in self._rules)

    def _rule_candidates(
        self, value: str, tier: str, *, hints: _Hints | None
    ) -> list[tuple[int, AssetIdentity]]:
        candidates: list[tuple[int, AssetIdentity]] = []
        for rule_tier, negative_priority, _order, rule, pattern in self._rules:
            if rule_tier != tier:
                continue
            if rule.get("auto_detect") is False and not (
                hints is not None and hints.has_declaration
            ):
                continue
            required_hints = [str(name) for name in (rule.get("requires_hint") or [])]
            if required_hints and (
                hints is None
                or any(not getattr(hints, name, "") for name in required_hints)
            ):
                continue
            match = pattern.fullmatch(value)
            if match is None:
                continue
            code = self._code_from_match(match, rule)
            market = self.normalize_market(str(rule.get("market") or ""))
            exchange = self.normalize_exchange(str(rule.get("exchange") or ""))
            kind = self.normalize_asset_kind(str(rule.get("asset_kind") or ""))
            listing = str(rule.get("listing_type") or "").lower()
            identity = self._identity(
                market=market,
                exchange=exchange,
                asset_kind=kind,
                listing_type=listing,
                code=code,
                rule_id=str(rule["id"]),
                source=tier,
            )
            candidates.append((-negative_priority, identity))
        return candidates

    def _directory_candidates(
        self, value: str, records: Iterable[Mapping[str, Any]]
    ) -> list[AssetIdentity]:
        query_tokens = {token.lower() for token in self.lookup_tokens(value)}
        candidates: list[AssetIdentity] = []
        for record in records:
            raw_code = str(
                record.get("code")
                or record.get("symbol")
                or record.get("ts_code")
                or ""
            ).strip()
            if not raw_code:
                continue
            record_tokens = {token.lower() for token in self.lookup_tokens(raw_code)}
            if not query_tokens.intersection(record_tokens):
                continue
            code = self._record_code(raw_code)
            exchange = self.normalize_exchange(str(record.get("exchange") or ""))
            market = self.normalize_market(str(record.get("market") or ""))
            if not market and exchange:
                market = self._exchange_markets.get(exchange, "")
            kind = self.normalize_asset_kind(
                str(record.get("asset_kind") or record.get("type") or "")
            )
            listing = str(record.get("listing_type") or "").strip().lower()
            if kind == "fund" and exchange and exchange != "OF":
                kind = "etf"
            if not listing:
                listing = "off_exchange" if exchange == "OF" else "on_exchange"
            candidates.append(
                self._identity(
                    market=market,
                    exchange=exchange,
                    asset_kind=kind,
                    listing_type=listing,
                    code=code,
                    rule_id="directory_record",
                    source="directory",
                    name=str(record.get("name") or ""),
                )
            )
        return list(self._dedupe(candidates))

    def _record_code(self, raw_code: str) -> str:
        value = self._normalize_input(raw_code)
        matches = []
        for _tier, _priority, _order, rule, pattern in self._rules:
            match = pattern.fullmatch(value)
            if match is not None:
                matches.append(self._code_from_match(match, rule))
        return matches[0] if matches else value.upper()

    def _identity(
        self,
        *,
        market: str,
        exchange: str,
        asset_kind: str,
        listing_type: str,
        code: str,
        rule_id: str,
        source: str,
        name: str = "",
    ) -> AssetIdentity:
        identifiers: dict[str, str] = {}
        search_path = None
        label = self._market_labels.get(exchange) or self._market_labels.get(market, market)
        probe = AssetIdentity(
            market=market,
            exchange=exchange,
            asset_kind=asset_kind,
            listing_type=listing_type,
            normalized_code=code,
            rule_id=rule_id,
            source=source,
        )
        for _priority, _order, item in self._provider_formats:
            if not self._format_matches(item.get("when") or {}, probe):
                continue
            for key, template in (item.get("outputs") or {}).items():
                identifiers.setdefault(
                    str(key),
                    str(template).format(
                        code=code,
                        market=market,
                        exchange=exchange,
                        asset_kind=asset_kind,
                    ),
                )
            if search_path is None and item.get("search_path"):
                search_path = str(item["search_path"])
        return AssetIdentity(
            market=market,
            exchange=exchange,
            asset_kind=asset_kind,
            listing_type=listing_type,
            normalized_code=code,
            rule_id=rule_id,
            source=source,
            identifiers=identifiers,
            name=name,
            search_path=search_path,
            market_label=label,
        )

    @staticmethod
    def _format_matches(when: Mapping[str, Any], identity: AssetIdentity) -> bool:
        for field_name in ("market", "exchange", "asset_kind", "listing_type"):
            expected = when.get(field_name)
            if expected is None:
                continue
            allowed = expected if isinstance(expected, list) else [expected]
            if getattr(identity, field_name) not in {str(value) for value in allowed}:
                return False
        return True

    def _filter_candidates(self, candidates, hints: _Hints):
        if not hints.has_declaration:
            return candidates
        if candidates and isinstance(candidates[0], tuple):
            return [
                (priority, identity)
                for priority, identity in candidates
                if self._compatible(identity, hints)
            ]
        return [identity for identity in candidates if self._compatible(identity, hints)]

    @staticmethod
    def _compatible(identity: AssetIdentity, hints: _Hints) -> bool:
        if hints.market and identity.market != hints.market:
            return False
        if hints.exchange and identity.exchange != hints.exchange:
            return False
        if hints.asset_kind:
            allowed = {hints.asset_kind}
            if hints.asset_kind == "fund":
                allowed.add("etf")
            if identity.asset_kind not in allowed:
                return False
        return not (
            hints.listing_type and identity.listing_type != hints.listing_type
        )

    @staticmethod
    def _identity_key(identity: AssetIdentity) -> tuple[str, ...]:
        return (
            identity.market,
            identity.exchange,
            identity.asset_kind,
            identity.listing_type,
            identity.normalized_code,
        )

    def _dedupe(self, candidates: Iterable[AssetIdentity]) -> tuple[AssetIdentity, ...]:
        out: list[AssetIdentity] = []
        seen: set[tuple[str, ...]] = set()
        for candidate in candidates:
            key = self._identity_key(candidate)
            if key in seen:
                continue
            seen.add(key)
            out.append(candidate)
        return tuple(out)

    def _result(
        self,
        raw_symbol: str,
        value: str,
        candidates: Iterable[AssetIdentity],
        *,
        reason: str,
    ) -> AssetIdentityResolution:
        unique = self._dedupe(candidates)
        ambiguous = len(unique) > 1
        return AssetIdentityResolution(
            raw_symbol,
            value,
            None if ambiguous or not unique else unique[0],
            unique,
            ambiguous=ambiguous,
            reason="ambiguous" if ambiguous else reason,
        )

    def _conflict_result(
        self,
        raw_symbol: str,
        value: str,
        candidates,
    ) -> AssetIdentityResolution:
        identities = [item[1] if isinstance(item, tuple) else item for item in candidates]
        return AssetIdentityResolution(
            raw_symbol,
            value,
            None,
            self._dedupe(identities),
            ambiguous=True,
            reason="declaration_conflict",
        )


def _identity_path() -> Path:
    configured = os.environ.get(IDENTITY_PATH_ENV)
    return (
        Path(configured).expanduser().resolve() if configured else DEFAULT_IDENTITY_PATH
    )


@lru_cache(maxsize=8)
def _load_resolver(path: str, mtime_ns: int, size: int) -> AssetIdentityResolver:
    _ = (mtime_ns, size)
    return AssetIdentityResolver.from_path(path)


def get_asset_identity_resolver() -> AssetIdentityResolver:
    path = _identity_path()
    stat = path.stat()
    return _load_resolver(str(path), stat.st_mtime_ns, stat.st_size)


def resolve_asset_identity(
    symbol: str,
    *,
    market: str | None = None,
    exchange: str | None = None,
    asset_kind: str | None = None,
    listing_type: str | None = None,
    records: Iterable[Mapping[str, Any]] | None = None,
) -> AssetIdentityResolution:
    return get_asset_identity_resolver().resolve(
        symbol,
        market=market,
        exchange=exchange,
        asset_kind=asset_kind,
        listing_type=listing_type,
        records=records,
    )


def validate_symbols(symbols: Iterable[object] | None) -> list[str]:
    """Return clean, unique symbols that match one complete identity rule.

    Identity resolution deliberately supports extracting a code from prose. Chat
    request fields are stricter: each list item itself must resolve, without that
    extraction fallback. This is format validation only; it does not require a
    catalog/database lookup and therefore keeps legacy symbols compatible.
    """

    if symbols is None:
        return []
    values: Iterable[object] = (symbols,) if isinstance(symbols, str) else symbols
    resolver = get_asset_identity_resolver()
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in values:
        if not isinstance(raw, str):
            logger.warning("invalid symbol dropped: %r", raw)
            continue
        symbol = unicodedata.normalize("NFKC", raw).strip().upper()
        resolution = resolver.resolve(symbol)
        if (
            not symbol
            or not resolution.resolved
            or resolution.normalized_input.upper() != symbol
        ):
            logger.warning("invalid symbol dropped: %r", raw)
            continue
        if symbol in seen:
            continue
        seen.add(symbol)
        normalized.append(symbol)
    return normalized
