"""领域实体与纯规则单元测试（测试计划 T-E 部分）。

覆盖：订单金额/回补分界/改价窗口、库存扣减与回补边界、购物车跨店、
营业时间（含跨零点）、密码与金额校验、配置范围、RBAC 矩阵。

这些用例全部只依赖 :mod:`waimai.domain`，不碰数据库与 Qt，执行时间是毫秒级。
"""

from __future__ import annotations

from datetime import date, datetime

import pytest

from waimai.domain.entities import (
    Cart,
    CartItem,
    Dish,
    DishStock,
    DisputeRecord,
    Order,
    OrderItem,
    PriceChangeRequest,
    RefundRecord,
    Review,
    Session,
    Shop,
    SystemConfig,
)
from waimai.domain.enums import (
    DisputeLiableParty,
    OrderStatus,
    Permission,
    RefundType,
    Role,
)
from waimai.domain.errors import BusinessRuleError, ConfigRangeError, ValidationError
from waimai.domain.rules import (
    format_cents,
    has_permission,
    parse_yuan,
    role_permissions,
    validate_config_value,
    validate_password,
)
from waimai.domain.config_spec import (
    ACCEPT_TIMEOUT_KEY,
    AUTO_COMPLETE_KEY,
)

NOW = datetime(2026, 1, 1, 10, 0, 0)


def _order(status: OrderStatus = OrderStatus.PENDING_PAYMENT, **overrides: object) -> Order:
    """构造一张订单，默认金额：商品 46.00 + 配送 3.00 + 打包 1.00 = 50.00。"""
    order = Order(
        order_id="OD0001",
        request_no="REQ0001",
        customer_id="1",
        shop_id="1",
        shop_name_snapshot="仙林小厨",
        status=status,
        goods_total_cents=4600,
        delivery_fee_cents=300,
        packing_fee_cents=100,
        payable_cents=5000,
        delivery_address="南京市栖霞区仙林大道 163 号",
    )
    for key, value in overrides.items():
        setattr(order, key, value)
    return order


# ---------------------------------------------------------------------------
# Order：金额与三个业务判定
# ---------------------------------------------------------------------------


def test_compute_payable_composition() -> None:
    """应付 = 商品 + 配送 + 打包 - 优惠。"""
    order = _order(discount_cents=500)
    assert order.compute_payable() == 4500


def test_compute_payable_never_negative() -> None:
    """优惠大于应收时应付向下取 0（不允许负数金额）。"""
    order = _order(discount_cents=9999)
    assert order.compute_payable() == 0


def test_is_manufactured_only_depends_on_timestamp() -> None:
    """回补分界只看 ``manufactured_at``，不看当前状态（REQ-018）。"""
    assert _order(OrderStatus.READY_TO_DISPATCH).is_manufactured() is False
    assert (
        _order(OrderStatus.READY_TO_DISPATCH, manufactured_at=NOW).is_manufactured()
        is True
    )


@pytest.mark.parametrize(
    ("status", "manufactured_at", "expected"),
    [
        (OrderStatus.PAID_WAITING_ACCEPT, None, True),
        (OrderStatus.ACCEPTED_COOKING, None, True),
        (OrderStatus.READY_TO_DISPATCH, NOW, False),
        (OrderStatus.DISPATCHING, NOW, False),
        (OrderStatus.DELIVERED, NOW, False),
        (OrderStatus.COMPLETED, NOW, False),
        # 关键：进入退款中/已退款后状态已丢失制作信息，仍必须按时间戳判断
        (OrderStatus.REFUNDING, NOW, False),
        (OrderStatus.REFUNDING, None, True),
        (OrderStatus.REFUNDED, NOW, False),
    ],
)
def test_should_restock_on_refund(
    status: OrderStatus, manufactured_at: datetime | None, expected: bool
) -> None:
    """未标记制作完成 → 回补；已标记 → 不回补（REQ-018 唯一分界）。"""
    order = _order(status, manufactured_at=manufactured_at)
    assert order.should_restock_on_refund() is expected


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (OrderStatus.PENDING_PAYMENT, False),
        (OrderStatus.PAID_WAITING_ACCEPT, True),
        (OrderStatus.ACCEPTED_COOKING, False),
        (OrderStatus.READY_TO_DISPATCH, False),
        (OrderStatus.DISPATCHING, False),
        (OrderStatus.COMPLETED, False),
    ],
)
def test_can_change_price_only_waiting_accept(
    status: OrderStatus, expected: bool
) -> None:
    """改价仅「已支付待接单」；接单后价格锁死（REQ-015）。"""
    assert _order(status).can_change_price() is expected


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        (OrderStatus.ACCEPTED_COOKING, True),
        (OrderStatus.READY_TO_DISPATCH, True),
        (OrderStatus.DISPATCHING, True),
        (OrderStatus.PAID_WAITING_ACCEPT, False),
        (OrderStatus.DELIVERED, False),
        (OrderStatus.PENDING_PAYMENT, False),
    ],
)
def test_can_request_refund_window(
    status: OrderStatus, expected: bool
) -> None:
    """仅制作中 / 待配送 / 配送中可直接申请退款（S3/S4/S5→S9）。"""
    assert _order(status).can_request_refund() is expected


@pytest.mark.parametrize("status", list(OrderStatus), ids=[s.name for s in OrderStatus])
def test_is_final_only_four_statuses(status: OrderStatus) -> None:
    """终态仅：已完成 / 已取消 / 已退款 / 配送失败。"""
    expected = status in {
        OrderStatus.COMPLETED,
        OrderStatus.CANCELLED,
        OrderStatus.REFUNDED,
        OrderStatus.DELIVERY_FAILED,
    }
    assert _order(status).is_final() is expected


def test_order_can_confirm_receipt_only_delivered() -> None:
    assert _order(OrderStatus.DELIVERED).can_confirm_receipt() is True
    assert _order(OrderStatus.DISPATCHING).can_confirm_receipt() is False


# ---------------------------------------------------------------------------
# DishStock：扣减 / 回补边界（REQ-005/009）
# ---------------------------------------------------------------------------


def test_stock_deduct_to_zero_and_sold_out() -> None:
    stock = DishStock("1", "1", date(2026, 1, 1), 5)
    assert stock.can_deduct(5) is True
    assert stock.deduct(5) == 0
    assert stock.is_sold_out() is True


def test_stock_deduct_insufficient_raises() -> None:
    stock = DishStock("1", "1", date(2026, 1, 1), 2)
    with pytest.raises(BusinessRuleError, match="库存不足"):
        stock.deduct(3)
    assert stock.qty == 2, "扣减失败不得改变库存"


@pytest.mark.parametrize("count", [0, -1])
def test_stock_rejects_non_positive_count(count: int) -> None:
    stock = DishStock("1", "1", date(2026, 1, 1), 5)
    with pytest.raises(ValidationError):
        stock.deduct(count)
    with pytest.raises(ValidationError):
        stock.replenish(count)


def test_stock_replenish_and_negative_initial() -> None:
    stock = DishStock("1", "1", date(2026, 1, 1), 1)
    assert stock.replenish(3) == 4
    with pytest.raises(ValidationError):
        DishStock("1", "1", date(2026, 1, 1), -1)


# ---------------------------------------------------------------------------
# Cart：同店约束与累加（REQ-007）
# ---------------------------------------------------------------------------


def test_cart_accumulates_same_dish_and_updates_price() -> None:
    cart = Cart(cart_id="C1", customer_id="1")
    dish = Dish("D1", "S1", "宫保鸡丁", 2500)
    cart.add(dish, 2)
    item = cart.add(Dish("D1", "S1", "宫保鸡丁", 2800), 1)
    assert item.qty == 3
    assert item.unit_price_cents == 2800, "再次加购应以最新现价为准"
    assert cart.total_qty() == 3
    assert cart.total_cents() == 8400


def test_cart_rejects_cross_shop() -> None:
    """购物车只能包含同一店铺的菜品；跨店必须先清空。"""
    cart = Cart(cart_id="C1", customer_id="1")
    cart.add(Dish("D1", "S1", "宫保鸡丁", 2500), 1)
    with pytest.raises(BusinessRuleError, match="同一店铺"):
        cart.add(Dish("D2", "S2", "牛肉面", 1800), 1)


def test_cart_can_switch_shop_when_empty() -> None:
    cart = Cart(cart_id="C1", customer_id="1")
    cart.add(Dish("D1", "S1", "宫保鸡丁", 2500), 1)
    cart.clear()
    item = cart.add(Dish("D2", "S2", "牛肉面", 1800), 1)
    assert item.qty == 1
    assert cart.shop_id == "S2"


def test_cart_remove_and_quantity_validation() -> None:
    cart = Cart(cart_id="C1", customer_id="1")
    cart.add(Dish("D1", "S1", "宫保鸡丁", 2500), 1)
    cart.remove("D1")
    assert cart.items == []
    with pytest.raises(ValidationError):
        CartItem("D1", "宫保鸡丁", 2500, 0)


# ---------------------------------------------------------------------------
# Shop：营业时间（含跨零点，REQ-003）
# ---------------------------------------------------------------------------


def _shop(open_time: str = "09:00", close_time: str = "21:00", is_open: bool = True) -> Shop:
    return Shop(
        shop_id="1",
        name="仙林小厨",
        owner_id="2",
        open_time=open_time,
        close_time=close_time,
        is_open=is_open,
    )


@pytest.mark.parametrize(
    ("moment", "expected"),
    [
        (datetime(2026, 1, 1, 9, 0), True),   # 开门瞬间
        (datetime(2026, 1, 1, 12, 30), True),
        (datetime(2026, 1, 1, 21, 0), True),  # 打烊瞬间仍可接单
        (datetime(2026, 1, 1, 8, 59), False),
        (datetime(2026, 1, 1, 21, 1), False),
    ],
)
def test_shop_business_hours(moment: datetime, expected: bool) -> None:
    assert _shop().accepting_orders(moment) is expected


def test_shop_closed_switch() -> None:
    shop = _shop()
    assert shop.accepting_orders(NOW) is True
    shop.switch(False)
    assert shop.accepting_orders(NOW) is False


@pytest.mark.parametrize(
    ("hour", "minute", "expected"),
    [(18, 0, True), (23, 30, True), (1, 0, True), (2, 0, True), (12, 0, False)],
)
def test_shop_cross_midnight_hours(hour: int, minute: int, expected: bool) -> None:
    """跨零点营业（18:00~02:00）在次日凌晨仍算营业中。"""
    shop = _shop(open_time="18:00", close_time="02:00")
    assert shop.accepting_orders(datetime(2026, 1, 2, hour, minute)) is expected


# ---------------------------------------------------------------------------
# 金额、密码、配置（纯规则）
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "cents"),
    [("12.30", 1230), ("￥8", 800), (" 7.5 ", 750), ("0.01", 1), ("100000", 10_000_000)],
)
def test_parse_yuan_valid(text: str, cents: int) -> None:
    assert parse_yuan(text) == cents


@pytest.mark.parametrize("text", ["", "abc", "0", "-1", "100000.01"])
def test_parse_yuan_invalid(text: str) -> None:
    with pytest.raises(ValidationError):
        parse_yuan(text)


@pytest.mark.parametrize(
    ("cents", "expected"),
    [(1230, "￥12.30"), (5, "￥0.05"), (0, "￥0.00")],
)
def test_format_cents(cents: int, expected: str) -> None:
    assert format_cents(cents) == expected


@pytest.mark.parametrize("password", ["abc12345", "ABCdef123", "a1" * 8])
def test_validate_password_accepts(password: str) -> None:
    validate_password(password)


@pytest.mark.parametrize(
    "password",
    ["abc1234", "abcdefgh", "12345678", "a1" * 17, "abc 1234", ""],
)
def test_validate_password_rejects(password: str) -> None:
    with pytest.raises(ValidationError):
        validate_password(password)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        (ACCEPT_TIMEOUT_KEY, 5),
        (ACCEPT_TIMEOUT_KEY, 60),
        (AUTO_COMPLETE_KEY, 2),
        (AUTO_COMPLETE_KEY, 72),
    ],
)
def test_config_value_within_range(key: str, value: int) -> None:
    validate_config_value(key, value)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        (ACCEPT_TIMEOUT_KEY, 4),
        (ACCEPT_TIMEOUT_KEY, 61),
        (AUTO_COMPLETE_KEY, 1),
        (AUTO_COMPLETE_KEY, 73),
    ],
)
def test_config_value_out_of_range(key: str, value: int) -> None:
    with pytest.raises(ConfigRangeError):
        validate_config_value(key, value)


def test_config_unknown_key_and_entity_range() -> None:
    with pytest.raises(ConfigRangeError):
        validate_config_value("order.unknown", 10)
    assert SystemConfig(key=ACCEPT_TIMEOUT_KEY, value=15).is_within_range() is True
    assert SystemConfig(key=AUTO_COMPLETE_KEY, value=100).is_within_range() is False
    assert SystemConfig.limits_for("order.unknown") is None


# ---------------------------------------------------------------------------
# RBAC（REQ-030）
# ---------------------------------------------------------------------------


def test_rbac_matrix_sizes_and_spot_checks() -> None:
    """四角色权限集合：顾客 7 / 商家 11 / 配送员 5 / 管理员 6。"""
    assert len(role_permissions(Role.CUSTOMER)) == 7
    assert len(role_permissions(Role.MERCHANT)) == 11
    assert len(role_permissions(Role.COURIER)) == 5
    assert len(role_permissions(Role.ADMIN)) == 6
    assert has_permission(Role.CUSTOMER, Permission.ORDER_CREATE) is True
    assert has_permission(Role.CUSTOMER, Permission.DISPUTE_JUDGE) is False
    assert has_permission(Role.MERCHANT, Permission.ORDER_MANUFACTURE) is True
    assert has_permission(Role.COURIER, Permission.DELIVERY_GRAB) is True
    assert has_permission(Role.ADMIN, Permission.DISPUTE_JUDGE) is True


def test_session_permissions_follow_role() -> None:
    session = Session(
        user_id="1", name="张三", role=Role.CUSTOMER, phone="13800000000"
    )
    assert Permission.ORDER_CREATE in session.permissions()
    assert Permission.ACCOUNT_MANAGE not in session.permissions()
    assert session.event_actor == "1"


# ---------------------------------------------------------------------------
# 其余实体的小校验（保证构造期就能挡住脏数据）
# ---------------------------------------------------------------------------


def test_refund_record_restock_must_match_type() -> None:
    """是否回补必须与退款类型一致（REQ-018）。"""
    with pytest.raises(ValidationError):
        RefundRecord("R1", "OD1", 1000, RefundType.AFTERSALE_REFUND, "售后", restock=True)
    refund = RefundRecord(
        "R1", "OD1", 1000, RefundType.CANCEL_REFUND, "取消", restock=True
    )
    refund.mark_arrived(NOW)
    assert refund.refunded is True and refund.arrived_at == NOW


def test_order_item_subtotal_must_be_consistent() -> None:
    with pytest.raises(ValidationError):
        OrderItem("OD1", "D1", "宫保鸡丁", 1000, 2, 1999)


def test_price_change_request_delta() -> None:
    request = PriceChangeRequest("P1", "OD1", 5000, 5500, "2")
    assert request.delta_cents() == 500
    assert request.is_increase() is True
    request.confirm(False, NOW)
    assert request.confirmed is False and request.confirmed_at == NOW


def test_review_level_range() -> None:
    with pytest.raises(ValidationError):
        Review("V1", "OD1", "1", "1", 0)
    with pytest.raises(ValidationError):
        Review("V1", "OD1", "1", "1", 6)


def test_dispute_judge_sets_fields() -> None:
    dispute = DisputeRecord("X1", "OD1", "1", "餐洒了")
    with pytest.raises(ValidationError):
        dispute.judge(DisputeLiableParty.COURIER, -1, 0, "9", NOW)
    dispute.judge(DisputeLiableParty.COURIER, 2000, 0, "9", NOW)
    assert dispute.is_judged() is True
    assert dispute.status == "已处理"
    assert dispute.compensation_cents == 2000
