"""Administrator read-only API for the callable factor catalogue."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query

from .factor_catalog import FactorCatalogError, factor_lookup, load_factor_catalog
from .templates import get_admin_user

router = APIRouter(prefix="/api/admin/factors", tags=["factors-files"])
AdminUser = Annotated[dict, Depends(get_admin_user)]
USAGE_PLAIN_PATH = (
    Path(__file__).resolve().parent.parent / "data" / "factors" / "usage_plain.json"
)


def _load_usage_plain(path: str | Path = USAGE_PLAIN_PATH) -> dict[str, str]:
    """Load optional plain-language usage notes without blocking the catalogue."""

    try:
        text = Path(path).read_text(encoding="utf-8")
    except OSError:
        return {}
    if not text.strip():
        return {}
    try:
        raw = json.loads(text)
    except json.JSONDecodeError:
        return {}
    if not isinstance(raw, dict):
        return {}
    return {
        str(key): str(value).strip() if value is not None else ""
        for key, value in raw.items()
    }


def _catalog_or_500() -> list[dict]:
    try:
        catalog = load_factor_catalog()
    except FactorCatalogError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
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
    return {"count": len(items), "items": items}


@router.get("/{factor_key}")
def get_factor(factor_key: str, _admin: AdminUser):
    item = factor_lookup(factor_key, catalog=_catalog_or_500())
    if item is None:
        raise HTTPException(status_code=404, detail="因子不存在")
    return item
