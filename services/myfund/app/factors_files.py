"""Administrator read-only API for the callable factor catalogue."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query

from .factor_catalog import FactorCatalogError, factor_lookup, load_factor_catalog
from .templates import get_admin_user

router = APIRouter(prefix="/api/admin/factors", tags=["factors-files"])
AdminUser = Annotated[dict, Depends(get_admin_user)]


def _catalog_or_500() -> list[dict]:
    try:
        return load_factor_catalog()
    except FactorCatalogError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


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
