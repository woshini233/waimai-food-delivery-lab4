"""SQLite 行 ↔ 领域实体 的双向映射（数据层的「翻译官」）。

为什么需要这一层（与实体层的三处约定差异，全部集中在这里处理）：

=============  ===================================  ======================================
差异点          实体层                               数据库层
=============  ===================================  ======================================
主键类型        ``str`` 业务 ID（可读、可日志化）      ``INTEGER PRIMARY KEY AUTOINCREMENT``
时间            ``datetime``（本地 naive）             ``TEXT`` ISO8601 UTC
布尔            ``bool``                              ``INTEGER`` 0/1
=============  ===================================  ======================================

额外约定：

* 订单实体的 ``order_id`` 落库为 ``orders.order_no``（对外单号），数据库的整数主键只在
  数据层内部用于外键关联；:class:`waimai.data.repositories.OrderRepository` 负责互相转换。
* 订单的 ``shop_name_snapshot``、配送/退款/评价/纠纷/日志的 ``order_id`` 需要 JOIN 才能得到，
  所以这些 ``*_from_row`` 函数允许调用方先做 JOIN 并补充别名字段。
* 只有数据库里真实存在的字段才参与写入（``*_columns`` 函数）；实体上的纯计算字段
  （如 ``Order.compute_payable``）不落库，避免出现「两个真相」。
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timezone
from typing import Any, Callable, Mapping, Sequence

from waimai.domain.entities import (
    Admin,
    CartItem,
    Customer,
    Courier,
    DeliveryRecord,
    Dish,
    DishStock,
    DisputeRecord,
    Merchant,
    OperationLog,
    Order,
    OrderItem,
    PriceChangeRequest,
    RefundRecord,
    Review,
    Session,
    Shop,
    SystemConfig,
    User,
)
from waimai.domain.enums import (
    DisputeLiableParty,
    OrderStatus,
    PaymentMethod,
    RefundType,
    Role,
)

#: 数据库时间文本格式（与 schema.sql 默认值一致：UTC、毫秒精度、带 +00:00）
ISO_FORMAT = "%Y-%m-%dT%H:%M:%S.%f+00:00"


# ---------------------------------------------------------------------------
# 基础转换
# ---------------------------------------------------------------------------


def to_iso(moment: datetime | None) -> str | None:
    """本地 naive datetime → UTC ISO8601 文本；``None`` 原样返回。"""
    if moment is None:
        return None
    return moment.astimezone(timezone.utc).strftime(ISO_FORMAT)


def from_iso(text: str | None) -> datetime | None:
    """UTC ISO8601 文本 → 本地 naive datetime；空值返回 ``None``。"""
    if not text:
        return None
    parsed = datetime.fromisoformat(text)
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone().replace(tzinfo=None)
    return parsed


def entity_id(value: int | str | None) -> str:
    """数据库主键 → 实体字符串 ID（``None`` → 空串，用于可空外键）。"""
    return "" if value is None else str(value)


def to_pk(value: str | int | None) -> int | None:
    """实体字符串 ID → 数据库整数主键；``None``/空串 → ``None``。"""
    if value is None or value == "":
        return None
    return int(value)


def to_bool_int(value: bool | int | None) -> int | None:
    """布尔 → 0/1；``None`` 原样返回。"""
    return None if value is None else int(bool(value))


def from_bool_int(value: int | None, default: bool = False) -> bool:
    """0/1 → 布尔；``None`` 返回 ``default``。"""
    return default if value is None else bool(value)


def row_get(row: Mapping[str, Any] | sqlite3.Row, key: str, default: Any = None) -> Any:
    """安全取列：不同查询的 JOIN 列不一致时避免 ``IndexError``。"""
    try:
        value = row[key]
    except (IndexError, KeyError):
        return default
    return default if value is None else value


def row_optional(row: Mapping[str, Any] | sqlite3.Row, key: str) -> Any:
    """取可空列（保留 ``None``，不套 default）。"""
    try:
        return row[key]
    except (IndexError, KeyError):
        return None


# ---------------------------------------------------------------------------
# 用户（users 单表 + 四个子类）
# ---------------------------------------------------------------------------


def user_from_row(
    row: sqlite3.Row,
    shop_id: str = "",
    active_order_count: int = 0,
) -> User:
    """users 行 → 对应角色的用户实体（角色由 ``role`` 列决定）。"""
    role = Role(row["role"])
    # 注意：子类的 role 是 init=False 的常量字段，不能作为构造参数传入，故 common 不含 role
    common = {
        "user_id": entity_id(row["id"]),
        "phone": row["phone"],
        "name": row["display_name"],
        "password_hash": row["password_hash"],
        "is_active": from_bool_int(row["is_active"], default=True),
        "must_change_password": from_bool_int(row["must_change_password"]),
        "created_at": from_iso(row_optional(row, "created_at")),
    }
    if role is Role.CUSTOMER:
        return Customer(default_address=row_get(row, "default_address", "") or "",
                        **common)
    if role is Role.MERCHANT:
        return Merchant(shop_id=shop_id, **common)
    if role is Role.COURIER:
        return Courier(
            online=from_bool_int(row_get(row, "online"), default=True),
            active_order_count=active_order_count,
            **common,
        )
    return Admin(**common)


def user_columns(user: User, password_hash: str | None = None) -> dict[str, Any]:
    """用户实体 → users 表的可写列（不含自增主键）。"""
    return {
        "phone": user.phone,
        "role": user.role.value,
        "password_hash": password_hash or user.password_hash,
        "display_name": user.name,
        "default_address": getattr(user, "default_address", None),
        "is_active": to_bool_int(user.is_active),
        "must_change_password": to_bool_int(user.must_change_password),
        "online": to_bool_int(getattr(user, "online", False)),
        "created_at": to_iso(user.created_at) or to_iso(datetime.now()),
    }


def session_from_user(user: User, shop_id: str = "") -> Session:
    """登录成功后构造内存会话（不落库）。"""
    return Session(
        user_id=user.user_id,
        name=user.name,
        role=user.role,
        phone=user.phone,
        shop_id=shop_id,
        must_change_password=user.must_change_password,
        login_at=datetime.now(),
    )


# ---------------------------------------------------------------------------
# 店铺 / 菜品 / 库存
# ---------------------------------------------------------------------------


def shop_from_row(row: sqlite3.Row) -> Shop:
    """shops 行 → Shop 实体；``business_hours`` 拆成开业/打烊两个时间串。"""
    hours = row_get(row, "business_hours", "09:00-21:00") or "09:00-21:00"
    open_time, _, close_time = hours.partition("-")
    return Shop(
        shop_id=entity_id(row["id"]),
        name=row["name"],
        owner_id=entity_id(row["owner_id"]),
        address=row_get(row, "address", "") or "",
        description=row_get(row, "description", "") or "",
        open_time=open_time or "09:00",
        close_time=close_time or "21:00",
        is_open=(row_get(row, "status", "营业中") == "营业中"),
        min_order_cents=0,
        delivery_fee_cents=row_get(row, "delivery_fee_cents", 0),
        packing_fee_cents=row_get(row, "packing_fee_cents", 0),
    )


def shop_columns(shop: Shop) -> dict[str, Any]:
    """Shop 实体 → shops 表的可写列。"""
    return {
        "name": shop.name,
        "address": shop.address,
        "phone": "",
        "business_hours": f"{shop.open_time}-{shop.close_time}",
        "status": "营业中" if shop.is_open else "休息中",
        "delivery_fee_cents": shop.delivery_fee_cents,
        "packing_fee_cents": shop.packing_fee_cents,
        "description": shop.description,
    }


def dish_from_row(row: sqlite3.Row) -> Dish:
    """dishes 行 → Dish 实体。"""
    return Dish(
        dish_id=entity_id(row["id"]),
        shop_id=entity_id(row["shop_id"]),
        name=row["name"],
        price_cents=row["price_cents"],
        category=row_get(row, "category", "其他") or "其他",
        description=row_get(row, "description", "") or "",
        is_on_sale=from_bool_int(row_get(row, "is_available", 1), default=True),
        sales_count=row_get(row, "sales_count", 0),
    )


def dish_columns(dish: Dish) -> dict[str, Any]:
    """Dish 实体 → dishes 表的可写列。"""
    return {
        "shop_id": to_pk(dish.shop_id),
        "name": dish.name,
        "category": dish.category,
        "description": dish.description,
        "price_cents": dish.price_cents,
        "is_available": to_bool_int(dish.is_on_sale),
        "sales_count": dish.sales_count,
    }


def stock_from_row(row: sqlite3.Row) -> DishStock:
    """dish_stock 行 → DishStock 实体（日期列转 ``date``）。"""
    return DishStock(
        shop_id=entity_id(row["shop_id"]),
        dish_id=entity_id(row["dish_id"]),
        stock_date=date.fromisoformat(row["stock_date"]),
        qty=row["quantity"],
    )


# ---------------------------------------------------------------------------
# 购物车
# ---------------------------------------------------------------------------


def cart_item_from_row(row: sqlite3.Row) -> CartItem:
    """cart_items JOIN dishes 后的行 → CartItem（名字/单价取菜品表现值）。"""
    return CartItem(
        dish_id=entity_id(row["dish_id"]),
        dish_name=row_get(row, "dish_name", "") or "",
        unit_price_cents=row_get(row, "price_cents", 0),
        qty=row["quantity"],
    )


# ---------------------------------------------------------------------------
# 订单与明细
# ---------------------------------------------------------------------------


def order_from_row(row: sqlite3.Row, items: Sequence[OrderItem]) -> Order:
    """orders 行（可 JOIN shops/退款表）→ Order 实体。"""
    status = OrderStatus(row["status"])
    return Order(
        order_id=row["order_no"],
        request_no=row["request_no"],
        customer_id=entity_id(row["customer_id"]),
        shop_id=entity_id(row["shop_id"]),
        shop_name_snapshot=row_get(row, "shop_name", "") or "",
        status=status,
        goods_total_cents=row["goods_total_cents"],
        delivery_fee_cents=row["delivery_fee_cents"],
        packing_fee_cents=row["packing_fee_cents"],
        payable_cents=row["payable_cents"],
        delivery_address=row["address_snapshot"],
        courier_id=entity_id(row_optional(row, "courier_id")) or None,
        payment_method=_payment_method(row_optional(row, "payment_method")),
        discount_cents=row_get(row, "discount_cents", 0),
        remark=row_get(row, "remark", "") or "",
        items=list(items),
        created_at=from_iso(row_optional(row, "created_at")),
        payment_deadline_at=from_iso(row_optional(row, "payment_deadline_at")),
        paid_at=from_iso(row_optional(row, "paid_at")),
        accepted_at=from_iso(row_optional(row, "accepted_at")),
        manufactured_at=from_iso(row_optional(row, "manufactured_at")),
        dispatch_ready_at=from_iso(row_optional(row, "dispatch_ready_at")),
        dispatch_timeout_notified_at=from_iso(
            row_optional(row, "dispatch_timeout_notified_at")
        ),
        delivered_at=from_iso(row_optional(row, "delivered_at")),
        completed_at=from_iso(row_optional(row, "completed_at")),
        cancelled_at=from_iso(row_optional(row, "cancelled_at")),
        refunded_at=from_iso(row_optional(row, "refunded_at")),
        cancel_reason=row_get(row, "cancel_reason", "") or "",
    )


def order_columns(order: Order, customer_pk: int, shop_pk: int) -> dict[str, Any]:
    """Order 实体 → orders 表全部可写列（新建订单用）。"""
    return {
        "order_no": order.order_id,
        "request_no": order.request_no,
        "customer_id": customer_pk,
        "shop_id": shop_pk,
        "courier_id": to_pk(order.courier_id),
        "status": order.status.value,
        "goods_total_cents": order.goods_total_cents,
        "delivery_fee_cents": order.delivery_fee_cents,
        "packing_fee_cents": order.packing_fee_cents,
        "discount_cents": order.discount_cents,
        "payable_cents": order.payable_cents,
        "payment_method": order.payment_method.value if order.payment_method else None,
        "address_snapshot": order.delivery_address,
        "remark": order.remark,
        "cancel_reason": order.cancel_reason,
        "created_at": to_iso(order.created_at) or to_iso(datetime.now()),
        "payment_deadline_at": to_iso(order.payment_deadline_at)
        or to_iso(datetime.now()),
        "paid_at": to_iso(order.paid_at),
        "accepted_at": to_iso(order.accepted_at),
        "manufactured_at": to_iso(order.manufactured_at),
        "dispatch_ready_at": to_iso(order.dispatch_ready_at),
        "dispatch_timeout_notified_at": to_iso(order.dispatch_timeout_notified_at),
        "delivered_at": to_iso(order.delivered_at),
        "completed_at": to_iso(order.completed_at),
        "cancelled_at": to_iso(order.cancelled_at),
    }


def order_update_columns(order: Order) -> dict[str, Any]:
    """Order 实体 → orders 表「状态迁移后」需要更新的列。"""
    columns = order_columns(order, customer_pk=0, shop_pk=0)
    for key in ("order_no", "request_no", "customer_id", "shop_id",
                "goods_total_cents", "delivery_fee_cents", "packing_fee_cents",
                "address_snapshot", "created_at", "payment_deadline_at"):
        columns.pop(key)
    columns["updated_at"] = to_iso(datetime.now())
    return columns


def order_item_from_row(row: sqlite3.Row) -> OrderItem:
    """order_items 行 → OrderItem 实体。"""
    return OrderItem(
        order_id=row_get(row, "order_no", ""),
        dish_id=entity_id(row_optional(row, "dish_id")),
        dish_name_snapshot=row["dish_name_snapshot"],
        unit_price_cents_snapshot=row["unit_price_cents"],
        qty=row["quantity"],
        subtotal_cents=row["subtotal_cents"],
    )


def order_item_columns(item: OrderItem, order_pk: int) -> dict[str, Any]:
    """OrderItem 实体 → order_items 表的可写列。"""
    return {
        "order_id": order_pk,
        "dish_id": to_pk(item.dish_id),
        "dish_name_snapshot": item.dish_name_snapshot,
        "unit_price_cents": item.unit_price_cents_snapshot,
        "quantity": item.qty,
        "subtotal_cents": item.subtotal_cents,
    }


def _payment_method(value: str | None) -> PaymentMethod | None:
    """数据库支付方式文本 → 枚举（空值/未知值返回 ``None``）。"""
    if not value:
        return None
    try:
        return PaymentMethod(value)
    except ValueError:  # pragma: no cover - 由 CHECK 约束保证不会发生
        return None


# ---------------------------------------------------------------------------
# 改价申请
# ---------------------------------------------------------------------------


def price_change_from_row(row: sqlite3.Row) -> PriceChangeRequest:
    """price_change_requests 行（JOIN orders 取 order_no）→ 实体。"""
    status = row_get(row, "status", "待确认")
    confirmed: bool | None = None
    if status == "已同意":
        confirmed = True
    elif status in {"已拒绝", "已失效"}:
        confirmed = False
    return PriceChangeRequest(
        request_id=entity_id(row["id"]),
        order_id=row_get(row, "order_no", "") or entity_id(row["order_id"]),
        requested_by=entity_id(row["requested_by"]),
        old_payable_cents=row["old_payable_cents"],
        new_payable_cents=row["new_payable_cents"],
        confirmed=confirmed,
        created_at=from_iso(row_optional(row, "created_at")),
        confirmed_at=from_iso(row_optional(row, "responded_at")),
        note=row_get(row, "reason", "") or "",
    )


def price_change_columns(request: PriceChangeRequest, order_pk: int,
                         requested_by_pk: int) -> dict[str, Any]:
    """改价申请实体 → price_change_requests 可写列。"""
    status = "待确认"
    if request.confirmed is True:
        status = "已同意"
    elif request.confirmed is False:
        status = "已拒绝"
    return {
        "order_id": order_pk,
        "requested_by": requested_by_pk,
        "old_payable_cents": request.old_payable_cents,
        "new_payable_cents": request.new_payable_cents,
        "status": status,
        "reason": request.note,
        "created_at": to_iso(request.created_at) or to_iso(datetime.now()),
        "responded_at": to_iso(request.confirmed_at),
    }


# ---------------------------------------------------------------------------
# 配送 / 退款 / 评价 / 纠纷
# ---------------------------------------------------------------------------


def delivery_from_row(row: sqlite3.Row) -> DeliveryRecord:
    """delivery_records 行（JOIN orders 取 order_no）→ 实体。"""
    return DeliveryRecord(
        delivery_id=entity_id(row["id"]),
        order_id=row_get(row, "order_no", "") or entity_id(row["order_id"]),
        courier_id=entity_id(row["courier_id"]),
        assign_type=row_get(row, "assign_type", "抢单"),
        status=row_get(row, "status", "待取餐"),
        grabbed_at=from_iso(row_optional(row, "assigned_at")),
        picked_up_at=from_iso(row_optional(row, "picked_up_at")),
        delivered_at=from_iso(row_optional(row, "delivered_at")),
        failed_at=from_iso(row_optional(row, "failed_at")),
        fail_reason=row_get(row, "failure_reason", "") or "",
    )


def delivery_columns(record: DeliveryRecord, order_pk: int, courier_pk: int,
                     status: str) -> dict[str, Any]:
    """配送记录实体 → delivery_records 可写列。"""
    return {
        "order_id": order_pk,
        "courier_id": courier_pk,
        "assign_type": record.assign_type,
        "status": status,
        "assigned_at": to_iso(record.grabbed_at) or to_iso(datetime.now()),
        "picked_up_at": to_iso(record.picked_up_at),
        "delivered_at": to_iso(record.delivered_at),
        "failed_at": to_iso(record.failed_at),
        "failure_reason": record.fail_reason,
        "updated_at": to_iso(datetime.now()),
    }


def refund_from_row(row: sqlite3.Row) -> RefundRecord:
    """refund_records 行（JOIN orders 取 order_no）→ 实体。"""
    refund_type = RefundType(row["refund_type"])
    return RefundRecord(
        refund_id=row["refund_no"],
        order_id=row_get(row, "order_no", "") or entity_id(row["order_id"]),
        amount_cents=row["amount_cents"],
        refund_type=refund_type,
        reason=row_get(row, "reason", "") or "",
        restock=from_bool_int(row["restock"]),
        operator_id=entity_id(row_optional(row, "operator_id")),
        created_at=from_iso(row_optional(row, "created_at")),
        arrived_at=from_iso(row_optional(row, "refunded_at")),
        refunded=(row_get(row, "status", "处理中") == "已退款"),
    )


def refund_columns(record: RefundRecord, order_pk: int,
                   operator_pk: int | None) -> dict[str, Any]:
    """退款记录实体 → refund_records 可写列。"""
    return {
        "refund_no": record.refund_id,
        "order_id": order_pk,
        "amount_cents": record.amount_cents,
        "refund_type": record.refund_type.value,
        "restock": to_bool_int(record.restock),
        "status": "已退款" if record.refunded else "处理中",
        "reason": record.reason,
        "operator_id": operator_pk,
        "created_at": to_iso(record.created_at) or to_iso(datetime.now()),
        "refunded_at": to_iso(record.arrived_at),
    }


def review_from_row(row: sqlite3.Row) -> Review:
    """reviews 行（JOIN orders 取 order_no/shop_id）→ 实体。"""
    return Review(
        review_id=entity_id(row["id"]),
        order_id=row_get(row, "order_no", "") or entity_id(row["order_id"]),
        customer_id=entity_id(row["customer_id"]),
        shop_id=entity_id(row_optional(row, "shop_id")),
        level=row["rating"],
        content=row_get(row, "content", "") or "",
        created_at=from_iso(row_optional(row, "created_at")),
    )


def review_columns(review: Review, order_pk: int, customer_pk: int) -> dict[str, Any]:
    """评价实体 → reviews 可写列。"""
    return {
        "order_id": order_pk,
        "customer_id": customer_pk,
        "rating": review.level,
        "content": review.content,
        "created_at": to_iso(review.created_at) or to_iso(datetime.now()),
    }


def dispute_from_row(row: sqlite3.Row) -> DisputeRecord:
    """dispute_records 行（JOIN orders 取 order_no）→ 实体。"""
    liable = row_optional(row, "liable_party")
    return DisputeRecord(
        dispute_id=entity_id(row["id"]),
        order_id=row_get(row, "order_no", "") or entity_id(row["order_id"]),
        complainant_id=entity_id(row_optional(row, "raised_by")),
        reason=row_get(row, "reason", "") or "",
        dispute_type=row_get(row, "dispute_type", "配送失败"),
        liable_party=DisputeLiableParty(liable) if liable else None,
        compensation_cents=row_get(row, "compensation_cents", 0),
        subsidy_cents=row_get(row, "subsidy_cents", 0),
        judged_by=entity_id(row_optional(row, "handled_by")),
        created_at=from_iso(row_optional(row, "created_at")),
        judged_at=from_iso(row_optional(row, "resolved_at")),
        status=row_get(row, "status", "待处理"),
    )


def dispute_columns(dispute: DisputeRecord, order_pk: int,
                    raised_by_pk: int | None) -> dict[str, Any]:
    """纠纷实体 → dispute_records 可写列。"""
    return {
        "order_id": order_pk,
        "dispute_type": dispute.dispute_type,
        "liable_party": dispute.liable_party.value if dispute.liable_party else None,
        "compensation_cents": dispute.compensation_cents,
        "subsidy_cents": dispute.subsidy_cents,
        "reason": dispute.reason,
        "raised_by": raised_by_pk,
        "handled_by": to_pk(dispute.judged_by),
        "status": dispute.status,
        "created_at": to_iso(dispute.created_at) or to_iso(datetime.now()),
        "resolved_at": to_iso(dispute.judged_at),
    }


# ---------------------------------------------------------------------------
# 操作日志 / 系统参数
# ---------------------------------------------------------------------------


def log_from_row(row: sqlite3.Row) -> OperationLog:
    """operation_logs 行（可 JOIN orders 取 order_no）→ 实体。"""
    role_value = row_optional(row, "actor_role")
    return OperationLog(
        log_id=entity_id(row["id"]),
        actor_id=entity_id(row_optional(row, "actor_id")),
        actor_role=Role(role_value) if role_value else Role.ADMIN,
        action=row["action"],
        target_type=row_get(row, "target_type", ""),
        target_id=row_get(row, "target_id", "") or "",
        before_state=row_get(row, "before_status", "") or "",
        after_state=row_get(row, "after_status", "") or "",
        detail=row_get(row, "note", "") or "",
        created_at=from_iso(row_optional(row, "created_at")),
        success=from_bool_int(row_get(row, "success", 1), default=True),
    )


def log_columns(log: OperationLog) -> dict[str, Any]:
    """操作日志实体 → operation_logs 可写列（order_id/shop_id 由仓库补整数主键）。"""
    return {
        "actor_id": to_pk(log.actor_id),
        "actor_role": log.actor_role.value,
        "action": log.action,
        "target_type": log.target_type,
        "target_id": log.target_id,
        "before_status": log.before_state or None,
        "after_status": log.after_state or None,
        "note": log.detail or None,
        "success": to_bool_int(log.success),
        "created_at": to_iso(log.created_at) or to_iso(datetime.now()),
    }


def config_from_row(row: sqlite3.Row) -> SystemConfig:
    """system_config 行 → 实体（``value_type`` 目前只用 int）。"""
    raw = row["config_value"]
    try:
        value = int(raw)
    except (TypeError, ValueError):  # pragma: no cover - 由写入方保证
        value = 0
    return SystemConfig(
        key=row["config_key"],
        value=value,
        description=row_get(row, "description", "") or "",
        updated_at=from_iso(row_optional(row, "updated_at")),
        updated_by=entity_id(row_optional(row, "updated_by")),
    )


#: 供仓库批量构建实体时复用
ROW_MAPPERS: dict[str, Callable[..., Any]] = {
    "user": user_from_row,
    "shop": shop_from_row,
    "dish": dish_from_row,
    "stock": stock_from_row,
    "delivery": delivery_from_row,
    "refund": refund_from_row,
    "review": review_from_row,
    "dispute": dispute_from_row,
    "log": log_from_row,
    "config": config_from_row,
}
