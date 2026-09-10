"""Administrator read-only API for the callable factor catalogue."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query

from .factor_catalog import (
    FACTOR_CATALOG_PATH,
    USAGE_PLAIN_PATH,
    FactorCatalogError,
    factor_file_fingerprint,
    factor_lookup,
    load_factor_catalog,
    log_factor_catalog_governance,
)
from .templates import get_admin_user

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/admin/factors", tags=["factors-files"])
AdminUser = Annotated[dict, Depends(get_admin_user)]
_GOVERNANCE_LOGGED = False


def _load_usage_plain(path: str | Path = USAGE_PLAIN_PATH) -> dict[str, str]:
    """Load optional plain-language usage notes without blocking the catalogue.

    Corrupt or unreadable files fall back to ``{}`` but always emit a warning
    so operators can see the failure.
    """

    resolved = Path(path)
    try:
        text = resolved.read_text(encoding="utf-8")
    except OSError as exc:
        logger.warning("usage_plain 无法读取，回退空字典：%s", exc)
        return {}
    if not text.strip():
        logger.warning("usage_plain 为空，回退空字典：%s", resolved)
        return {}
    try:
        raw = json.loads(text)
    except json.JSONDecodeError as exc:
        logger.warning("usage_plain JSON 损坏，回退空字典：%s", exc)
        return {}
    if not isinstance(raw, dict):
        logger.warning("usage_plain 根节点不是对象，回退空字典：%s", resolved)
        return {}
    return {
        str(key): str(value).strip() if value is not None else ""
        for key, value in raw.items()
    }


def factor_governance_fingerprints(
    *,
    catalog_path: str | Path = FACTOR_CATALOG_PATH,
    usage_path: str | Path = USAGE_PLAIN_PATH,
) -> dict[str, dict]:
    """Content hashes for the language overlay files so edits are traceable."""

    return {
        "catalog": factor_file_fingerprint(catalog_path),
        "usage_plain": factor_file_fingerprint(usage_path),
    }


def _catalog_or_500() -> list[dict]:
    global _GOVERNANCE_LOGGED
    try:
        catalog = load_factor_catalog()
    except FactorCatalogError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    if not _GOVERNANCE_LOGGED:
        _GOVERNANCE_LOGGED = True
        log_factor_catalog_governance()
    usage_plain = _load_usage_plain()
    return [
        {
            **item,
            "usage_plain": usage_plain.get(str(item.get("factor_key") or ""), ""),
        }
        for item in catalog
    ]


@router.get("")
def list_factors(
    _admin: AdminUser,
    source: str | None = Query(None),
    factor_type: str | None = Query(None, alias="type"),
    enabled: bool | None = Query(None),
):
    """List the complete seed with optional primary-source/type/enabled filters."""

    items = _catalog_or_500()
    if source:
        wanted = source.strip().casefold()
        items = [
            item
            for item in items
            if wanted
            in {
                str(value).casefold()
                for value in item.get("sources") or [item.get("source")]
            }
        ]
    if factor_type:
        wanted = factor_type.strip().casefold()
        items = [
            item
            for item in items
            if str(item.get("factor_type") or "").casefold() == wanted
            or str(item.get("category") or "").casefold() == wanted
        ]
    if enabled is not None:
        items = [item for item in items if bool(item.get("enabled")) is enabled]
    return {
        "count": len(items),
        "items": items,
        "fingerprints": factor_governance_fingerprints(),
    }


@router.get("/{factor_key}")
def get_factor(factor_key: str, _admin: AdminUser):
    item = factor_lookup(factor_key, catalog=_catalog_or_500())
    if item is None:
        raise HTTPException(status_code=404, detail="因子不存在")
    return item
