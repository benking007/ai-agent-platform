"""SkillPay 对外 skill 注册表。

本表只记录「一个 skill id → 至多一个 SkillPay 商品」。加新 skill 时在
``SKILLPAY_SKILLS`` 加一行，再写该 skill 自己的领域模块。本表不扫描目录、
不挂载路由；``main.py`` 仍手写 ``include_router``。

计费方案只有三种：平台商品、按次 402（关闭）、不收费。站内
``payment.payment_callback`` 的点数入账不属于任何一行。部署约定是
``MYFUND_EXT_PAY_MODE=direct``：不要打开 per_call / paid / 402，也不要在
这里调用 ``ExtPay.deliver``。订阅的原文保护留在 SkillPay，本表只记下选择。
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from pathlib import Path

_SERVICE_DIR = Path(__file__).resolve().parent.parent

# 生产与代码默认都保持 direct。按次 402 通道继续关闭。
DEPLOYED_EXT_PAY_MODE = "direct"
UNREGISTERED_SKU = "未登记"


class IdentityScheme(str, Enum):
    INSTALL = "install"
    EXTERNAL_ID = "externalId"
    NONE = "无"


class BillingScheme(str, Enum):
    PLATFORM_PRODUCT = "平台商品"
    PER_CALL_402_CLOSED = "按次 402（关闭）"
    FREE = "不收费"


class Delivery(str, Enum):
    """一项 Skill 在平台上的交付。订阅走云端保护；一次性才交付完整包。"""

    ONE_TIME_FULL = "一次性完整交付"
    SUBSCRIPTION_CLOUD = "订阅 + 云端保护"


@dataclass(frozen=True, slots=True)
class SkillPayProduct:
    """一行 skill 的唯一商品。``sku_id is None`` 表示尚未登记，不能借用别的 sku。"""

    sku_id: str | None
    delivery: Delivery
    listed: bool

    def sku_label(self) -> str:
        return self.sku_id if self.sku_id else UNREGISTERED_SKU

    def charge_label(self) -> str:
        if self.delivery is Delivery.SUBSCRIPTION_CLOUD:
            return "订阅"
        return "一次性"


@dataclass(frozen=True, slots=True)
class SkillPaySkill:
    skill_id: str
    package_dir: str
    server_entry: str
    identity: IdentityScheme
    billing: BillingScheme
    product: SkillPayProduct | None = None
    runtime_entry: str | None = None

    def package_path(self) -> Path:
        return _SERVICE_DIR / self.package_dir


# 盯盘宝没有自己的 sku。按单独订阅登记，未上架；不要填股票分析的 SKU。
# 本地包仍是完整 CLI，上架时的云端保护由平台做。
MYFUND_WATCH = SkillPaySkill(
    skill_id="myfund-watch",
    package_dir="skills/myfund-watch",
    server_entry="app.ext_watch.router",
    runtime_entry="app.ext_watch_engine.start_engine",
    identity=IdentityScheme.INSTALL,
    billing=BillingScheme.PLATFORM_PRODUCT,
    product=SkillPayProduct(
        sku_id=None,
        delivery=Delivery.SUBSCRIPTION_CLOUD,
        listed=False,
    ),
)

# 股票分析只登记 runtime-config.json 的 sku。近端壳只回当前任务的压缩指令。
MYFUND_STOCK_ANALYSIS = SkillPaySkill(
    skill_id="myfund-stock-analysis",
    package_dir="skills/myfund-stock-analysis",
    server_entry="app.ext_router.router",
    identity=IdentityScheme.EXTERNAL_ID,
    billing=BillingScheme.PLATFORM_PRODUCT,
    product=SkillPayProduct(
        sku_id="S0806000207837813",
        delivery=Delivery.SUBSCRIPTION_CLOUD,
        listed=True,
    ),
)

SKILLPAY_SKILLS: tuple[SkillPaySkill, ...] = (
    MYFUND_WATCH,
    MYFUND_STOCK_ANALYSIS,
)


def _validate(rows: tuple[SkillPaySkill, ...]) -> None:
    skill_ids = [row.skill_id for row in rows]
    if any(not skill_id or any(ch in skill_id for ch in " ,/") for skill_id in skill_ids):
        raise ValueError("skill id 必须是单个目录名，不能写成套餐")
    if len(skill_ids) != len(set(skill_ids)):
        raise ValueError("skill id 重复")
    skus = [
        row.product.sku_id
        for row in rows
        if row.product is not None and row.product.sku_id
    ]
    if len(skus) != len(set(skus)):
        raise ValueError("同一个 SkillPay sku 不能登记到多行")
    allowed_billing = set(BillingScheme)
    for row in rows:
        if row.billing not in allowed_billing:
            raise ValueError(f"非法计费方案: {row.skill_id}")
        if row.product is not None and row.product.delivery not in set(Delivery):
            raise ValueError(f"非法交付方式: {row.skill_id}")


_validate(SKILLPAY_SKILLS)


def skill_by_id(skill_id: str) -> SkillPaySkill | None:
    key = (skill_id or "").strip()
    for row in SKILLPAY_SKILLS:
        if row.skill_id == key:
            return row
    return None


def product_skill_ids() -> frozenset[str]:
    """站内目录与管理端编辑要排除的对外商品包。"""
    return frozenset(row.skill_id for row in SKILLPAY_SKILLS)


def is_product_skill(name: str) -> bool:
    key = (name or "").strip()
    if not key:
        return False
    if key in product_skill_ids():
        return True
    lowered = key.lower()
    return any(skill_id.lower() == lowered for skill_id in product_skill_ids())
