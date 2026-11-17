"""Administrator read-only API for the callable factor catalogue."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query

from app.factor_catalog import (
    FACTOR_CATALOG_PATH,
    USAGE_PLAIN_PATH,
    FactorCatalogError,
    factor_file_fingerprint,
    factor_lookup,
    load_factor_catalog,
    log_factor_catalog_governance,
    search_factors,
)
from app.templates import get_admin_user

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
    q: str | None = Query(None),
    factor_key: str | None = Query(None),
    display_name: str | None = Query(None),
    display_name_en: str | None = Query(None),
    alias: str | None = Query(None),
    alias_en: str | None = Query(None),
    category: str | None = Query(None),
    subcategory: str | None = Query(None),
    scope: str | None = Query(None),
    tier: str | None = Query(None),
    coverage: str | None = Query(None),
    page: int | None = Query(None, ge=1),
    page_size: int | None = Query(None, ge=1, le=200),
):
    """List the complete seed with optional source/type/enabled and taxonomy filters."""

    items = _catalog_or_500()
    result = search_factors(
        q=q,
        factor_key=factor_key,
        display_name=display_name,
        display_name_en=display_name_en,
        alias=alias,
        alias_en=alias_en,
        category=category,
        subcategory=subcategory,
        scope=scope,
        tier=tier,
        coverage=coverage,
        enabled=enabled,
        source=source,
        factor_type=factor_type,
        type_matches_category=True,
        page=page,
        page_size=page_size,
        catalog=items,
    )
    paginate = page is not None or page_size is not None
    payload = {
        "count": result["count"] if paginate else result["total"],
        "items": result["items"],
        "fingerprints": factor_governance_fingerprints(),
    }
    if paginate:
        payload["total"] = result["total"]
        payload["page"] = result.get("page")
        payload["page_size"] = result.get("page_size")
    return payload


@router.get("/{factor_key}")
def get_factor(factor_key: str, _admin: AdminUser):
    item = factor_lookup(factor_key, catalog=_catalog_or_500())
    if item is None:
        raise HTTPException(status_code=404, detail="因子不存在")
    return item
