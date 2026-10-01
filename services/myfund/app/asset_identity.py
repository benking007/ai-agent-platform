"""Canonical security identity resolution backed by a versioned manifest.

The resolver deliberately has no database dependency.  Callers that already own a
database connection, or a ``core_instruments`` row, pass those rows through
``records``.  Code rules only narrow the market.  They do not treat every Hong
Kong listing as equity, and they do not invent a US venue.

``open_asset_kinds`` emits one candidate per coarse type.  More than one candidate
is ambiguous until a record's ``instrument_type`` picks one.  A bare US ticker
sets ``venue_open`` and leaves ``exchange`` empty; ``NASDAQ:`` / ``NYSE:`` /
``AMEX:`` keep the venue the user wrote.  Hong Kong's only venue in this product
is HKEX, so that exchange is not a guess.  Names are never used to invent an
HK ETF or index.
"""

from __future__ import annotations

import json
import logging
import os
import re
import unicodedata
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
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
    venue_open: bool = False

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
            "venue_open": self.venue_open,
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

    def open_listing(self) -> AssetIdentity | None:
        """One market, code, and venue, even when the coarse type is still open.

        Declaration conflicts stay unresolved.  Mixed types are not collapsed
        to equity; the returned identity leaves ``asset_kind`` blank.
        """

        if self.reason == "declaration_conflict" or not self.candidates:
            return None
        if self.resolved and self.identity is not None:
            return self.identity
        markets = {item.market for item in self.candidates}
        codes = {item.normalized_code for item in self.candidates}
        exchanges = {item.exchange for item in self.candidates}
        if len(markets) != 1 or len(codes) != 1 or len(exchanges) != 1:
            return None
        kinds = {item.asset_kind for item in self.candidates}
        base = self.candidates[0]
        if len(kinds) == 1:
            return base
        return replace(base, asset_kind="")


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
            raw_open = rule.get("open_asset_kinds")
            if raw_open is not None and (
                not isinstance(raw_open, list)
                or not raw_open
                or any(not str(item).strip() for item in raw_open)
            ):
                raise ValueError(f"invalid open_asset_kinds on {rule_id}")
            if "venue_open" in rule and not isinstance(rule.get("venue_open"), bool):
                raise ValueError(f"invalid venue_open on {rule_id}")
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
        directory_all = self._directory_candidates(value, records or ())

        explicit = self._finish_rule_tier(
            raw_symbol,
            value,
            self._rule_candidates(value, "explicit", hints=None),
            hints,
            directory_all,
            reason="explicit",
        )
        if explicit is not None:
            return explicit

        if directory_all:
            directory = self._filter_candidates(directory_all, hints)
            if directory:
                return self._result(
                    raw_symbol,
                    value,
                    self._fill_open_fields(directory, hints),
                    reason="directory",
                )
            if hints.has_declaration:
                return self._conflict_result(raw_symbol, value, directory_all)

        fallback = self._finish_rule_tier(
            raw_symbol,
            value,
            self._rule_candidates(value, "fallback", hints=hints),
            hints,
            directory_all,
            reason="fallback",
        )
        if fallback is not None:
            return fallback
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
        directory_all = self._directory_candidates(value, records or ())
        explicit = self._filter_candidates(
            self._rule_candidates(value, "explicit", hints=None), hints
        )
        if explicit:
            top_priority = max(candidate[0] for candidate in explicit)
            selected = [item for priority, item in explicit if priority == top_priority]
            selected = self._filter_candidates(
                self._overlay_master(selected, directory_all), hints
            )
            return self._dedupe(self._fill_open_fields(selected, hints))
        directory = self._filter_candidates(directory_all, hints)
        fallback = self._filter_candidates(
            self._rule_candidates(value, "fallback", hints=hints), hints
        )
        fallback_identities = self._overlay_master(
            [item for _priority, item in fallback], directory_all
        )
        fallback_identities = self._filter_candidates(fallback_identities, hints)
        return self._dedupe(
            [
                *directory,
                *self._fill_open_fields(fallback_identities, hints),
            ]
        )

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
            listing = str(rule.get("listing_type") or "").lower()
            venue_open = bool(rule.get("venue_open"))
            for kind in self._rule_kinds(rule):
                identity = self._identity(
                    market=market,
                    exchange=exchange,
                    asset_kind=kind,
                    listing_type=listing,
                    code=code,
                    rule_id=str(rule["id"]),
                    source=tier,
                    venue_open=venue_open,
                )
                candidates.append((-negative_priority, identity))
        return candidates

    def _rule_kinds(self, rule: Mapping[str, Any]) -> list[str]:
        raw_open = rule.get("open_asset_kinds")
        if isinstance(raw_open, list) and raw_open:
            return [self.normalize_asset_kind(str(item)) for item in raw_open]
        return [self.normalize_asset_kind(str(rule.get("asset_kind") or ""))]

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
            exchange_stated = "exchange" in record
            exchange = self.normalize_exchange(str(record.get("exchange") or ""))
            market = self.normalize_market(str(record.get("market") or ""))
            if not market and exchange:
                market = self._exchange_markets.get(exchange, "")
            raw_kind = str(
                record.get("instrument_type") or record.get("asset_kind") or ""
            ).strip()
            if not raw_kind:
                raw_type = str(record.get("type") or "").strip()
                # hk/us are catalog families, not coarse types.
                if raw_type.lower() not in {"hk", "us"}:
                    raw_kind = raw_type
            kind = self.normalize_asset_kind(raw_kind) if raw_kind else ""
            listing = str(record.get("listing_type") or "").strip().lower()
            if kind == "fund" and exchange and exchange != "OF":
                kind = "etf"
            if not listing:
                listing = "off_exchange" if exchange == "OF" else "on_exchange"
            # A missing exchange key is unknown, not a stated blank venue.
            # Otherwise a search row that only carries ts_code would wipe
            # XSHG/HKEX and drop the .SH/.HK suffix.
            venue_open = not exchange and not exchange_stated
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
                    venue_open=venue_open,
                )
            )
        return self._prefer_stated_kind(self._dedupe(candidates))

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
        venue_open: bool = False,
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
            venue_open=venue_open,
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
        if hints.exchange:
            if not (identity.venue_open and not identity.exchange) and (
                identity.exchange != hints.exchange
            ):
                return False
        if hints.asset_kind and identity.asset_kind:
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
            "1" if identity.venue_open else "0",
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

    def _finish_rule_tier(
        self,
        raw_symbol: str,
        value: str,
        pairs: list[tuple[int, AssetIdentity]],
        hints: _Hints,
        directory: list[AssetIdentity],
        *,
        reason: str,
    ) -> AssetIdentityResolution | None:
        if not pairs:
            return None
        filtered = self._filter_candidates(pairs, hints)
        if not filtered:
            if hints.has_declaration:
                return self._conflict_result(
                    raw_symbol, value, [item for _priority, item in pairs]
                )
            return None
        top_priority = max(priority for priority, _item in filtered)
        selected = [item for priority, item in filtered if priority == top_priority]
        overlaid = self._overlay_master(selected, directory)
        refiltered = self._filter_candidates(overlaid, hints)
        if refiltered:
            return self._result(
                raw_symbol,
                value,
                self._fill_open_fields(refiltered, hints),
                reason=reason,
            )
        if hints.has_declaration and overlaid:
            return self._conflict_result(raw_symbol, value, overlaid)
        return None

    def _overlay_master(
        self,
        identities: list[AssetIdentity],
        directory: list[AssetIdentity],
    ) -> list[AssetIdentity]:
        """Replace guessed type/venue with facts carried by matching records."""

        if not identities:
            return []
        if not directory:
            return list(identities)
        kept: list[AssetIdentity] = []
        any_match = False
        for identity in identities:
            matches = [
                item
                for item in directory
                if item.normalized_code.upper() == identity.normalized_code.upper()
                and (not item.market or item.market == identity.market)
            ]
            if not matches:
                kept.append(identity)
                continue
            any_match = True
            kinds = {item.asset_kind for item in matches if item.asset_kind}
            if kinds and identity.asset_kind and identity.asset_kind not in kinds:
                continue
            kind = next(iter(kinds)) if len(kinds) == 1 else identity.asset_kind
            stated = [item for item in matches if not item.venue_open]
            exchange = identity.exchange
            venue_open = identity.venue_open
            if stated:
                venues = {item.exchange for item in stated}
                if len(venues) == 1:
                    exchange = next(iter(venues))
                    venue_open = False
            name = next((item.name for item in matches if item.name), identity.name)
            source = "master" if kinds or stated else identity.source
            kept.append(
                self._clone(
                    identity,
                    asset_kind=kind,
                    exchange=exchange,
                    venue_open=venue_open,
                    name=name,
                    source=source,
                )
            )
        if not kept and any_match:
            return list(directory)
        return kept

    def _fill_open_fields(
        self, identities: Iterable[AssetIdentity], hints: _Hints
    ) -> list[AssetIdentity]:
        filled: list[AssetIdentity] = []
        for identity in identities:
            exchange = identity.exchange
            venue_open = identity.venue_open
            kind = identity.asset_kind
            if identity.venue_open and hints.exchange and not identity.exchange:
                exchange = hints.exchange
                venue_open = False
            if not identity.asset_kind and hints.asset_kind:
                kind = hints.asset_kind
            filled.append(
                self._clone(
                    identity,
                    exchange=exchange,
                    asset_kind=kind,
                    venue_open=venue_open,
                )
            )
        return filled

    def _clone(self, identity: AssetIdentity, **changes: Any) -> AssetIdentity:
        return self._identity(
            market=identity.market,
            exchange=changes.get("exchange", identity.exchange),
            asset_kind=changes.get("asset_kind", identity.asset_kind),
            listing_type=identity.listing_type,
            code=identity.normalized_code,
            rule_id=identity.rule_id,
            source=changes.get("source", identity.source),
            name=changes.get("name", identity.name),
            venue_open=changes.get("venue_open", identity.venue_open),
        )

    def _prefer_stated_kind(
        self, candidates: Iterable[AssetIdentity]
    ) -> list[AssetIdentity]:
        grouped: dict[tuple[str, str], list[AssetIdentity]] = {}
        order: list[tuple[str, str]] = []
        for item in candidates:
            key = (item.market, item.normalized_code.upper())
            if key not in grouped:
                order.append(key)
                grouped[key] = []
            grouped[key].append(item)
        out: list[AssetIdentity] = []
        for key in order:
            group = grouped[key]
            typed = [item for item in group if item.asset_kind]
            out.extend(typed or group)
        return out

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
    """Return clean, unique symbols whose shape matches one market.

    Identity resolution deliberately supports extracting a code from prose. Chat
    request fields are stricter: each list item itself must match, without that
    extraction fallback. An open US venue or an open Hong Kong type still counts
    as one symbol. Two markets, or a declaration conflict, does not. This is
    format validation only; it does not require a catalog lookup.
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
        codes = {item.normalized_code.upper() for item in resolution.candidates}
        markets = {item.market for item in resolution.candidates}
        recognized = resolution.resolved or (
            resolution.reason != "declaration_conflict"
            and bool(resolution.candidates)
            and len(codes) == 1
            and len(markets) == 1
        )
        if (
            not symbol
            or not recognized
            or resolution.normalized_input.upper() != symbol
        ):
            logger.warning("invalid symbol dropped: %r", raw)
            continue
        if symbol in seen:
            continue
        seen.add(symbol)
        normalized.append(symbol)
    return normalized
