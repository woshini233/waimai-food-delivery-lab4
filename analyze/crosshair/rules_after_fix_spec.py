"""领域规则：RBAC 权限矩阵、系统参数范围校验、两个定时阈值判定、金额与密码校验。

这些函数是**纯函数**（除显式传入 now 外不读环境、不查库），因此可以被单元测试穷举覆盖。
"""

from __future__ import annotations

import re
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from typing import TYPE_CHECKING

from waimai.domain.config_spec import (
    ACCEPT_TIMEOUT_KEY,
    AUTO_COMPLETE_KEY,
    DEFAULT_CONFIG_VALUES as CONFIG_DEFAULTS,
    limits_for,
)
from waimai.domain.enums import OrderStatus, Permission, Role
from waimai.domain.errors import (
    ConfigRangeError,
    PermissionDeniedError,
    ValidationError,
)

if TYPE_CHECKING:  # 仅类型检查期需要，运行期不导入以避免 entities<->rules 循环
    from waimai.domain.entities import Order, Session

#: 配送员同时在途订单上限（REQ-012 的调度约束，可在报告中说明为工程取值）。
COURIER_MAX_ACTIVE_ORDERS = 3

#: 单个菜品单次最多购买份数（防止恶意下单占库存）。
MAX_ITEM_QTY = 99

#: 订单号前缀与幂等请求号前缀。
ORDER_ID_PREFIX = "OD"
REQUEST_NO_PREFIX = "REQ"

#: 密码策略：8~32 位，必须同时包含字母与数字（REQ-002）。
PASSWORD_PATTERN = re.compile(r"^(?=.*[A-Za-z])(?=.*\d)[\x21-\x7e]{8,32}$")

#: 手机号格式：11 位数字、以 1 开头（REQ-001；与 ``users.phone`` 的 CHECK 一致）。
PHONE_PATTERN = re.compile(r"^1\d{10}$")

#: 金额文本允许的写法：仅 ASCII 十进制数字 + 至多一个小数点（拒绝指数、符号、全角数字）。
#: 注意用 ``[0-9]`` 而非 ``\d``：Python 的 ``\d`` 会匹配全角等 Unicode 数字。
AMOUNT_TEXT_PATTERN = re.compile(r"^[0-9]+(?:\.[0-9]+)?$")

#: 单笔金额上限（元），防止误输入天价（沿用实验三实现的 100000 元）。
MAX_AMOUNT_YUAN = Decimal("100000")

#: 系统参数默认值（首次建库写入，管理员可在 5~60 / 2~72 范围内修改，REQ-013/022/029）。
DEFAULT_CONFIG_VALUES: dict[str, int] = CONFIG_DEFAULTS


def role_permissions(role: Role) -> frozenset[Permission]:
    """返回角色拥有的权限码集合（RBAC 矩阵，REQ-030）。"""
    view_own = {Permission.ORDER_VIEW_OWN, Permission.ORDER_CREATE, Permission.ORDER_CANCEL}
    customer = view_own | {
        Permission.ORDER_CONFIRM,
        Permission.REFUND_REQUEST,
        Permission.PRICE_CHANGE_CONFIRM,
        Permission.REVIEW_CREATE,
    }
    merchant = {
        Permission.ORDER_VIEW_SHOP,
        Permission.ORDER_ACCEPT,
        Permission.ORDER_REJECT,
        Permission.ORDER_MANUFACTURE,
        Permission.PRICE_CHANGE_REQUEST,
        Permission.REFUND_APPROVE,
        Permission.DISH_MANAGE,
        Permission.STOCK_REPLENISH,
        Permission.SHOP_MANAGE,
        Permission.STAT_VIEW_SHOP,
        Permission.LOG_VIEW_OWN_SHOP,
    }
    courier = {
        Permission.ORDER_VIEW_OWN,
        Permission.DELIVERY_GRAB,
        Permission.DELIVERY_PICKUP,
        Permission.DELIVERY_DELIVER,
        Permission.DELIVERY_FAIL,
    }
    admin = {
        Permission.ORDER_VIEW_ALL,
        Permission.DISPUTE_JUDGE,
        Permission.ACCOUNT_MANAGE,
        Permission.CONFIG_UPDATE,
        Permission.LOG_VIEW_GLOBAL,
        Permission.REFUND_APPROVE,
    }
    matrix = {
        Role.CUSTOMER: customer,
        Role.MERCHANT: merchant,
        Role.COURIER: courier,
        Role.ADMIN: admin,
    }
    return frozenset(matrix[role])


def has_permission(role: Role, permission: Permission) -> bool:
    """角色是否拥有某权限码。"""
    return permission in role_permissions(role)


def require_permission(session: Session, permission: Permission) -> None:
    """权限不足时抛 :class:`PermissionDeniedError`（服务层与 UI 双层校验的第一层）。"""
    if not has_permission(session.role, permission):
        raise PermissionDeniedError(
            f"{session.role.value}没有「{permission.value}」权限"
        )


def require_same_customer(order: Order, session: Session) -> None:
    """顾客只能操作自己的订单（数据范围校验）。"""
    if session.role is Role.CUSTOMER and order.customer_id != session.user_id:
        raise PermissionDeniedError("只能操作自己的订单")


def require_shop_owner(order: Order, shop_id: str, session: Session) -> None:
    """商家只能操作本店订单（数据范围校验）。"""
    if session.role is Role.MERCHANT and order.shop_id != shop_id:
        raise PermissionDeniedError("只能操作本店订单")


def validate_password(password: str) -> None:
    """密码强度校验（REQ-002）：8~32 位、字母 + 数字。"""
    if not PASSWORD_PATTERN.match(password):
        raise ValidationError("密码需 8~32 位，且同时包含字母和数字")


def validate_phone(phone: str) -> None:
    """手机号格式校验（REQ-001）：11 位数字、以 1 开头。

    库表 ``users.phone`` 上有长度 CHECK 与 UNIQUE 约束，但约束报错是
    ``sqlite3.IntegrityError``（非业务异常），会越过 UI 的 ``except WaimaiError``
    把窗口拖进异常状态；因此写库前必须先用本函数在领域层拦一道。
    """
    if not PHONE_PATTERN.match(phone):
        raise ValidationError("请输入 11 位手机号（以 1 开头）")


def validate_item_qty(qty: int) -> None:
    """购买份数校验：1~99。"""
    if not 1 <= qty <= MAX_ITEM_QTY:
        raise ValidationError(f"购买份数必须在 1~{MAX_ITEM_QTY} 之间")


def validate_config_value(key: str, value: int) -> None:
    """系统参数范围校验（REQ-013：5~60 分钟；REQ-022：2~72 小时）。"""
    limits = limits_for(key)
    if limits is None:
        raise ConfigRangeError(f"未知的系统参数：{key}")
    low, high = limits
    if not low <= value <= high:
        raise ConfigRangeError(f"参数 {key} 必须在 {low}~{high} 之间，当前 {value}")


def accept_timeout_seconds(minutes: int) -> int:
    """把「超时未接单分钟数」换成秒，供扫描器比较。"""
    validate_config_value(ACCEPT_TIMEOUT_KEY, minutes)
    return minutes * 60


def auto_complete_seconds(hours: int) -> int:
    """把「送达后自动完成小时数」换成秒。"""
    validate_config_value(AUTO_COMPLETE_KEY, hours)
    return hours * 3600


def is_accept_timeout_expired(order: Order, now: datetime, minutes: int) -> bool:
    """待配送订单是否已超过「无骑手接单」阈值（S4 自环提醒，REQ-013）。

    仅对「待配送」状态生效；阈值只比较 ``dispatch_ready_at``（制作完成时刻）到 now。
    """
    if order.status is not OrderStatus.READY_TO_DISPATCH or order.dispatch_ready_at is None:
        return False
    return (now - order.dispatch_ready_at).total_seconds() >= accept_timeout_seconds(minutes)


def is_auto_complete_due(order: Order, now: datetime, hours: int) -> bool:
    """已送达订单是否到达「送达后自动完成」阈值（REQ-022）。"""
    if order.status is not OrderStatus.DELIVERED or order.delivered_at is None:
        return False
    return (now - order.delivered_at).total_seconds() >= auto_complete_seconds(hours)


def format_cents(cents: int) -> str:
    """整数分 → ``￥12.30``（UI 展示统一入口，避免各处手写除法）。"""
    return f"￥{cents / 100:.2f}"


def parse_yuan(text: str) -> int:
    """用户输入的「元」文本 → 整数分；非法输入抛 :class:`ValidationError`。

    实验四修复了三个缺陷（详见 ``实验4/test/evidence/unit_before_fix.txt``）：

    * **D-1** 非有限/非十进制文本逃逸：``"nan"`` 曾抛 ``ValueError``（UI 未捕获，
      直接崩溃），``"1e3"``、全角数字 ``"１２"`` 又被 ``float()`` 误接受；
    * **D-2** 精度丢失：``0.005`` 元先判正、后 ``round()`` 得 0 分，绕过金额下限；
    * **D-3** 舍入规则：``1.005`` / ``12.345`` 受二进制浮点误差影响落到 100/1234 分，
      与「四舍五入」的预期不符（Python 内置 ``round`` 还是银行家舍入）。

    现在的实现：严格文本校验 → ``Decimal`` 精确解析 → ``ROUND_HALF_UP`` 折算到分。
    """
    cleaned = text.strip().removeprefix("￥").strip()
    if not cleaned:
        raise ValidationError("金额不能为空")
    if not AMOUNT_TEXT_PATTERN.match(cleaned):
        raise ValidationError(f"金额格式不正确：{text}")
    try:
        value = Decimal(cleaned)
    except InvalidOperation as exc:  # pragma: no cover - 正则表达式已提前拦截
        raise ValidationError(f"金额格式不正确：{text}") from exc
    if value <= 0:
        raise ValidationError("金额必须大于 0")
    if value > MAX_AMOUNT_YUAN:
        raise ValidationError("金额过大")
    cents = int((value * 100).quantize(Decimal("1"), rounding=ROUND_HALF_UP))
    if cents <= 0:
        raise ValidationError("金额必须大于 0")
    return cents


def parse_yuan_no_bare_error(text: str) -> None:
    """parse_yuan 只应抛 ValidationError，不应让裸 ValueError/TypeError 逃逸。

    pre: True
    post: True
    """
    try:
        parse_yuan(text)
    except ValidationError:
        return
