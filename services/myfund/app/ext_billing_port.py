"""技能计费端口。direct 直接调用资源工厂，不读 Payment-Proof。

业务侧只提交本次卖什么（skill id、主体、输入规范串）、金额、商品名和工厂。
资源 id 由这三项算出。支付宝按次协议仍在 ExtPay，本模块不新增商户环境变量。
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any


class BillingRejected(ValueError):
    """调用方传入了与本次输入无关的资源 id。"""


@dataclass(frozen=True, slots=True)
class Sale:
    skill_id: str
    subject: str
    canonical_input: str
    amount: str
    goods_name: str


def canonical_input_json(payload: Mapping[str, Any]) -> str:
    return json.dumps(
        dict(payload),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    )


def derived_resource_id(sale: Sale) -> str:
    """覆盖 skill、主体和本次输入。不是路由常量。"""
    if not sale.skill_id or not sale.canonical_input:
        raise BillingRejected("缺少 skill 或本次输入")
    material = f"{sale.skill_id}\n{sale.subject}\n{sale.canonical_input}"
    digest = hashlib.sha256(material.encode("utf-8")).hexdigest()
    return f"skill:{sale.skill_id}:{digest}"


def require_derived_resource_id(sale: Sale, resource_id: str) -> str:
    derived = derived_resource_id(sale)
    if resource_id != derived:
        raise BillingRejected("资源 id 必须覆盖 skill、主体和本次输入")
    return derived


def fulfill_direct(sale: Sale, factory: Callable[[str | None], Any]) -> Any:
    """不读 Payment-Proof，不写 ext_pay_order。订单号为空。"""
    derived_resource_id(sale)
    return factory(None)


def fulfill_paid(
    sale: Sale,
    factory: Callable[[str], Any],
    pay: Any,
    payment_proof: str | None,
) -> Any:
    """按次协议留给 ExtPay。资源 id 只使用本次输入推导的值。"""
    return pay.deliver(
        payment_proof,
        amount=sale.amount,
        resource_id=derived_resource_id(sale),
        goods_name=sale.goods_name,
        create_resource=factory,
    )
