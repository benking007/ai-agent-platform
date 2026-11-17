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

import json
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


class DbFailurePolicy(str, Enum):
    """用量库失败时拒绝还是放行。只有分析这一行显式放行。"""

    ALLOW = "allow"
    REJECT = "reject"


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
    channel_db_failure: DbFailurePolicy | None = None
    goods_name: str | None = None

    def package_path(self) -> Path:
        return _SERVICE_DIR / self.package_dir


# 盯盘宝没有自己的 sku。按单独订阅登记，未上架；不要填股票分析的 SKU。
# 本地包仍是完整 CLI，上架时的云端保护由平台做。
MYFUND_WATCH = SkillPaySkill(
    skill_id="myfund-watch",
    package_dir="skills/myfund-watch",
    server_entry="myfund_legacy.ext_watch.router",
    runtime_entry="myfund_legacy.ext_watch_engine.run_engine",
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
    server_entry="myfund_legacy.ext_router.router",
    identity=IdentityScheme.EXTERNAL_ID,
    billing=BillingScheme.PLATFORM_PRODUCT,
    product=SkillPayProduct(
        sku_id="S0806000207837813",
        delivery=Delivery.SUBSCRIPTION_CLOUD,
        listed=True,
    ),
    # 用量库异常时放行只属于这一行，不是渠道门禁的默认策略。
    channel_db_failure=DbFailurePolicy.ALLOW,
)

# 选股宝单独一行。商品号还没有，保持未登记、未上架。
# 不复用股票分析的 sku、商品名、远端地址和资源标识。
MYFUND_STOCK_PICK = SkillPaySkill(
    skill_id="myfund-stock-pick",
    package_dir="skills/myfund-stock-pick",
    server_entry="myfund_legacy.ext_pick.run_pick",
    identity=IdentityScheme.NONE,
    billing=BillingScheme.PLATFORM_PRODUCT,
    product=SkillPayProduct(
        sku_id=None,
        delivery=Delivery.SUBSCRIPTION_CLOUD,
        listed=False,
    ),
    goods_name="选股宝",
)

SKILLPAY_SKILLS: tuple[SkillPaySkill, ...] = (
    MYFUND_WATCH,
    MYFUND_STOCK_ANALYSIS,
    MYFUND_STOCK_PICK,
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
        if row.skill_id == "myfund-stock-analysis":
            if row.channel_db_failure is not DbFailurePolicy.ALLOW:
                raise ValueError("分析这一行必须显式配置用量库失败放行")
        elif row.channel_db_failure is DbFailurePolicy.ALLOW:
            raise ValueError("用量库失败放行不能复制到其他 skill")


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


# 分析样板专用，下一个收费 skill 不能复用。
ANALYSIS_RESOURCE_ID = "/ext/v1/analyze"
ANALYSIS_AMOUNT_ENV = "MYFUND_EXT_PAY_ANALYZE_AMOUNT"
ANALYSIS_GOODS_NAME = "myfund 股票分析"
_PAID_MODES = frozenset({"per_call", "paid", "402"})


@dataclass(frozen=True, slots=True)
class NextSkillDeclaration:
    """评审用的声明，不会写入 SKILLPAY_SKILLS。"""

    skill_id: str
    sku_id: str | None
    delivery: Delivery
    billing: BillingScheme
    resource_id: str | None = None
    amount_env: str | None = None
    goods_name: str | None = None
    remote_url: str | None = None
    wires_payment_callback: bool = False
    ext_pay_mode: str = DEPLOYED_EXT_PAY_MODE


def analysis_remote_url() -> str:
    row = skill_by_id("myfund-stock-analysis")
    if row is None:
        raise ValueError("缺少股票分析注册行")
    payload = json.loads((row.package_path() / "runtime-config.json").read_text())
    return str(payload["remoteUrl"])


def validate_next_paid_skill(decl: NextSkillDeclaration) -> None:
    """下一个收费 skill 只声明自己的平台商品。不把它登记进本表。"""
    if decl.skill_id in product_skill_ids():
        raise ValueError("不要改写已有 skill 行来冒充新商品")
    if decl.billing is not BillingScheme.PLATFORM_PRODUCT:
        raise ValueError("下一个收费 skill 的计费方案必须是它自己的平台商品")
    analysis = skill_by_id("myfund-stock-analysis")
    analysis_sku = analysis.product.sku_id if analysis and analysis.product else None
    if not decl.sku_id or decl.sku_id == analysis_sku:
        raise ValueError("必须登记自己的 SkillPay SKU，不能复用股票分析")
    if decl.delivery not in (Delivery.ONE_TIME_FULL, Delivery.SUBSCRIPTION_CLOUD):
        raise ValueError("交付方式必须是一次性或订阅")
    if decl.resource_id == ANALYSIS_RESOURCE_ID:
        raise ValueError("不能复用分析的 RESOURCE_ID")
    if decl.amount_env == ANALYSIS_AMOUNT_ENV:
        raise ValueError("不能复用 MYFUND_EXT_PAY_ANALYZE_AMOUNT")
    if decl.goods_name == ANALYSIS_GOODS_NAME:
        raise ValueError("不能复用商品名「myfund 股票分析」")
    if decl.remote_url and decl.remote_url == analysis_remote_url():
        raise ValueError("不能复用分析的 remoteUrl")
    if decl.wires_payment_callback:
        raise ValueError("不能接进 payment_callback")
    if decl.ext_pay_mode.strip().lower() in _PAID_MODES:
        raise ValueError("MYFUND_EXT_PAY_MODE 不能被改成 402")


def is_product_skill(name: str) -> bool:
    key = (name or "").strip()
    if not key:
        return False
    if key in product_skill_ids():
        return True
    lowered = key.lower()
    return any(skill_id.lower() == lowered for skill_id in product_skill_ids())
