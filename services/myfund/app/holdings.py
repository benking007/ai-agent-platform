"""用户持仓 CRUD。行情、汇率、OCR 与交易流水留待后续里程碑。"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from .auth import get_current_user
from .db import get_conn

router = APIRouter(prefix="/holdings", tags=["holdings"])

_ASSET_TYPES = {"stock", "hk", "us", "fund", "gold"}
_GOLD_SUB_TYPES = {"accumulated", "physical"}


class HoldingCreate(BaseModel):
    asset_type: Any = None
    gold_sub_type: Any = None
    symbol: Any = None
    name: Any = ""
    market: Any = "CN"
    currency: Any = "CNY"
    quantity: Any = None
    cost_price: Any = None
    cost_amount: Any = None
    bank_code: Any = None
    buy_date: Any = None
    account: Any = None
    note: Any = None


class HoldingUpdate(BaseModel):
    quantity: Any = None
    cost_price: Any = None
    cost_amount: Any = None
    buy_date: Any = None
    account: Any = None
    note: Any = None


def _text(value: Any, *, default: str | None = None) -> str | None:
    if value is None:
        return default
    return str(value).strip()


def _decimal(value: Any, *, field_name: str) -> Decimal:
    try:
        number = Decimal(str(value).strip())
    except (InvalidOperation, TypeError, ValueError) as exc:
        raise HTTPException(
            status_code=400, detail=f"{field_name} 不是有效数值"
        ) from exc
    if not number.is_finite():
        raise HTTPException(status_code=400, detail=f"{field_name} 必须是有限数值")
    return number


def _decimal_string(value: Decimal) -> str:
    if value == 0:
        return "0"
    return format(value.normalize(), "f")


def _quantity(value: Any) -> Decimal:
    quantity = _decimal(value, field_name="quantity")
    if quantity <= 0:
        raise HTTPException(status_code=400, detail="quantity 必须大于 0")
    return quantity


def _costs(
    quantity: Decimal,
    cost_price_raw: Any,
    cost_amount_raw: Any,
) -> tuple[str, str]:
    cost_price = (
        _decimal(cost_price_raw, field_name="cost_price")
        if cost_price_raw is not None
        else None
    )
    cost_amount = (
        _decimal(cost_amount_raw, field_name="cost_amount")
        if cost_amount_raw is not None
        else None
    )
    if cost_price is None and cost_amount is None:
        raise HTTPException(
            status_code=400, detail="cost_price 与 cost_amount 至少填写一个"
        )
    if cost_amount is None:
        cost_amount = quantity * cost_price
    elif cost_price is None:
        cost_price = cost_amount / quantity
    return _decimal_string(cost_price), _decimal_string(cost_amount)


def _holding_dict(row) -> dict:
    return dict(row)


def _get_owned_holding(conn, user_id: int, holding_id: int):
    row = conn.execute(
        "SELECT * FROM holdings WHERE id = ? AND user_id = ?",
        (holding_id, user_id),
    ).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail="持仓不存在")
    return row


@router.get("")
def list_holdings(user: dict = Depends(get_current_user)):  # noqa: B008
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM holdings WHERE user_id = ? "
            "ORDER BY created_at DESC, id DESC",
            (user["id"],),
        ).fetchall()
    return {"items": [_holding_dict(row) for row in rows]}


@router.post("", status_code=201)
def create_holding(
    body: HoldingCreate,
    user: dict = Depends(get_current_user),  # noqa: B008
):
    asset_type = (_text(body.asset_type, default="") or "").lower()
    if asset_type not in _ASSET_TYPES:
        raise HTTPException(
            status_code=400,
            detail="asset_type 仅支持 stock|hk|us|fund|gold",
        )

    gold_sub_type = _text(body.gold_sub_type)
    if gold_sub_type is not None:
        gold_sub_type = gold_sub_type.lower()
        if gold_sub_type not in _GOLD_SUB_TYPES:
            raise HTTPException(
                status_code=400,
                detail="gold_sub_type 仅支持 accumulated|physical",
            )
    if asset_type == "gold" and gold_sub_type is None:
        raise HTTPException(status_code=400, detail="gold 持仓必须填写 gold_sub_type")
    if asset_type != "gold":
        gold_sub_type = None

    symbol = _text(body.symbol, default="") or ""
    if not symbol:
        raise HTTPException(status_code=400, detail="symbol 不能为空")
    quantity = _quantity(body.quantity)
    cost_price, cost_amount = _costs(quantity, body.cost_price, body.cost_amount)

    values = (
        user["id"],
        asset_type,
        gold_sub_type,
        symbol,
        _text(body.name, default="") or "",
        _text(body.market, default="CN") or "CN",
        _text(body.currency, default="CNY") or "CNY",
        _decimal_string(quantity),
        cost_price,
        cost_amount,
        _text(body.bank_code),
        _text(body.buy_date),
        _text(body.account),
        _text(body.note),
    )
    with get_conn() as conn:
        duplicate = conn.execute(
            "SELECT id FROM holdings "
            "WHERE user_id = ? AND asset_type = ? AND symbol = ? "
            "AND (gold_sub_type = ? OR (gold_sub_type IS NULL AND ? IS NULL))",
            (user["id"], asset_type, symbol, gold_sub_type, gold_sub_type),
        ).fetchone()
        if duplicate is not None:
            raise HTTPException(status_code=409, detail="该持仓已存在")
        cur = conn.execute(
            "INSERT INTO holdings "
            "(user_id, asset_type, gold_sub_type, symbol, name, market, currency, "
            "quantity, cost_price, cost_amount, bank_code, buy_date, account, note) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            values,
        )
        row = conn.execute(
            "SELECT * FROM holdings WHERE id = ? AND user_id = ?",
            (cur.lastrowid, user["id"]),
        ).fetchone()
    return _holding_dict(row)


@router.put("/{holding_id}")
def update_holding(
    holding_id: int,
    body: HoldingUpdate,
    user: dict = Depends(get_current_user),  # noqa: B008
):
    fields_set = body.model_fields_set
    with get_conn() as conn:
        row = _get_owned_holding(conn, user["id"], holding_id)
        assignments: list[str] = []
        params: list[Any] = []

        quantity_changed = "quantity" in fields_set
        quantity = (
            _quantity(body.quantity) if quantity_changed else _quantity(row["quantity"])
        )
        if quantity_changed:
            assignments.append("quantity = ?")
            params.append(_decimal_string(quantity))

        price_changed = "cost_price" in fields_set
        amount_changed = "cost_amount" in fields_set
        if price_changed or amount_changed or quantity_changed:
            if price_changed and not amount_changed:
                if body.cost_price is None:
                    price_raw, amount_raw = None, row["cost_amount"]
                else:
                    price_raw, amount_raw = body.cost_price, None
            elif amount_changed and not price_changed:
                if body.cost_amount is None:
                    price_raw, amount_raw = row["cost_price"], None
                else:
                    price_raw, amount_raw = None, body.cost_amount
            elif price_changed and amount_changed:
                price_raw, amount_raw = body.cost_price, body.cost_amount
            elif row["cost_price"] is not None:
                price_raw, amount_raw = row["cost_price"], None
            else:
                price_raw, amount_raw = None, row["cost_amount"]
            cost_price, cost_amount = _costs(quantity, price_raw, amount_raw)
            assignments.extend(("cost_price = ?", "cost_amount = ?"))
            params.extend((cost_price, cost_amount))

        for field_name in ("buy_date", "account", "note"):
            if field_name in fields_set:
                assignments.append(f"{field_name} = ?")
                params.append(_text(getattr(body, field_name)))

        if assignments:
            assignments.append("updated_at = datetime('now')")
            params.extend((holding_id, user["id"]))
            conn.execute(
                f"UPDATE holdings SET {', '.join(assignments)} "
                "WHERE id = ? AND user_id = ?",
                params,
            )
            row = _get_owned_holding(conn, user["id"], holding_id)
    return _holding_dict(row)


@router.delete("/{holding_id}")
def delete_holding(
    holding_id: int,
    user: dict = Depends(get_current_user),  # noqa: B008
):
    with get_conn() as conn:
        _get_owned_holding(conn, user["id"], holding_id)
        conn.execute(
            "DELETE FROM holdings WHERE id = ? AND user_id = ?",
            (holding_id, user["id"]),
        )
    return {"deleted": holding_id}
