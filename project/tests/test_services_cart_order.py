"""购物车 + 下单/支付/取消/评价服务测试（M3，REQ-007~010/015/016/021/022/031）。

覆盖三条关键链路：
1. 购物车校验（上架、同店、库存、单量上限）与结算预览；
2. 下单：扣库存 + 建单 + 清购物车同事务、价格快照、幂等 request_no；
3. 支付/取消/确认收货/评价的状态与退款记录。
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from waimai.data.repositories import RefundRepository
from waimai.domain.enums import (
    OrderStatus,
    PaymentMethod,
    RefundType,
    Role,
)
from waimai.domain.errors import (
    BusinessRuleError,
    PaymentError,
    PermissionDeniedError,
    ValidationError,
)


def _shop(factory, *, stock: int = 10, price_cents: int = 2500, is_open: bool = True):
    """商家 + 店铺 + 一道菜 + 当日库存。"""
    merchant = factory.user(Role.MERCHANT)
    shop = factory.shop(merchant.user_id, is_open=is_open)
    dish = factory.dish(shop.shop_id, price_cents=price_cents)
    factory.stock(shop.shop_id, dish.dish_id, quantity=stock)
    return factory.users.by_id(merchant.user_id), shop, dish


def _customer(factory):
    return factory.user(Role.CUSTOMER)


# ---------------------------------------------------------------------------
# 购物车（M3）
# ---------------------------------------------------------------------------


def test_empty_cart_view(factory, cart_svc) -> None:
    customer = _customer(factory)
    view = cart_svc.view(customer.user_id)

    assert view.is_empty is True
    assert view.shop is None
    assert view.payable_cents == 0
    assert view.can_checkout is True


def test_add_item_computes_fees(factory, cart_svc) -> None:
    """2 份 × 25 元 + 配送 3 元 + 打包 1 元 = 54 元。"""
    _, _, dish = _shop(factory)
    customer = _customer(factory)

    view = cart_svc.add(customer.user_id, dish.dish_id, 2)

    assert view.is_empty is False
    assert view.goods_total_cents == 5000
    assert view.delivery_fee_cents == 300
    assert view.packing_fee_cents == 100
    assert view.payable_cents == 5400
    assert view.cart.items[0].qty == 2
    assert view.cart.items[0].unit_price_cents == 2500


def test_add_same_dish_accumulates(factory, cart_svc) -> None:
    _, _, dish = _shop(factory)
    customer = _customer(factory)

    cart_svc.add(customer.user_id, dish.dish_id, 1)
    view = cart_svc.add(customer.user_id, dish.dish_id, 2)

    assert len(view.cart.items) == 1
    assert view.cart.items[0].qty == 3
    assert view.goods_total_cents == 7500


def test_cross_shop_requires_clear(factory, cart_svc) -> None:
    """一个购物车只能装同一家店，换店必须先清空（与实验二 UI 一致）。"""
    _, _, first_dish = _shop(factory)
    _, _, second_dish = _shop(factory)
    customer = _customer(factory)
    cart_svc.add(customer.user_id, first_dish.dish_id, 1)

    with pytest.raises(ValidationError, match="请先清空"):
        cart_svc.add(customer.user_id, second_dish.dish_id, 1)

    cart_svc.clear(customer.user_id)
    view = cart_svc.add(customer.user_id, second_dish.dish_id, 1)
    assert view.cart.shop_id == second_dish.shop_id


def test_add_off_sale_dish_rejected(factory, cart_svc) -> None:
    _, shop, _ = _shop(factory)
    off = factory.dish(shop.shop_id, name="下架菜", is_on_sale=False)
    customer = _customer(factory)

    with pytest.raises(ValidationError, match="已下架"):
        cart_svc.add(customer.user_id, off.dish_id, 1)


def test_add_more_than_stock_rejected(factory, cart_svc) -> None:
    _, _, dish = _shop(factory, stock=2)
    customer = _customer(factory)

    with pytest.raises(ValidationError, match="仅剩 2 份"):
        cart_svc.add(customer.user_id, dish.dish_id, 3)


def test_add_respects_max_item_qty(factory, cart_svc) -> None:
    """单个菜品最多 99 份（rules.MAX_ITEM_QTY）。"""
    _, _, dish = _shop(factory, stock=200)
    customer = _customer(factory)
    cart_svc.add(customer.user_id, dish.dish_id, 99)

    with pytest.raises(ValidationError, match="最多购买 99 份"):
        cart_svc.add(customer.user_id, dish.dish_id, 1)


def test_set_quantity_and_zero_removes(factory, cart_svc) -> None:
    _, _, dish = _shop(factory)
    customer = _customer(factory)
    cart_svc.add(customer.user_id, dish.dish_id, 1)

    view = cart_svc.set_quantity(customer.user_id, dish.dish_id, 4)
    assert view.cart.items[0].qty == 4

    view = cart_svc.set_quantity(customer.user_id, dish.dish_id, 0)
    assert view.is_empty is True


def test_remove_and_clear(factory, cart_svc) -> None:
    _, _, dish = _shop(factory)
    customer = _customer(factory)
    cart_svc.add(customer.user_id, dish.dish_id, 1)

    assert cart_svc.remove(customer.user_id, dish.dish_id).is_empty is True

    cart_svc.add(customer.user_id, dish.dish_id, 1)
    assert cart_svc.clear(customer.user_id).is_empty is True


def test_view_warns_when_shop_closed(factory, cart_svc) -> None:
    """店铺休息：结算页出阻断提示，can_checkout=False。"""
    _, _, dish = _shop(factory, is_open=False)
    customer = _customer(factory)

    view = cart_svc.add(customer.user_id, dish.dish_id, 1)

    assert any("休息中" in warning for warning in view.warnings)
    assert view.can_checkout is False


def test_view_warns_when_stock_dropped_after_add(factory, cart_svc, db) -> None:
    """加购后库存被别人买走：结算时二次校验（REQ-010）。"""
    _, shop, dish = _shop(factory, stock=2)
    customer = _customer(factory)
    cart_svc.add(customer.user_id, dish.dish_id, 2)
    with db.transaction():
        factory.stocks.set_quantity(shop.shop_id, dish.dish_id,
                                    factory.clock.now().date(), 0)

    view = cart_svc.view(customer.user_id)

    assert any("库存不足" in warning for warning in view.warnings)
    assert view.can_checkout is False


# ---------------------------------------------------------------------------
# 下单（M3）
# ---------------------------------------------------------------------------


def test_place_order_creates_pending_and_deducts_stock(factory, cart_svc, order_svc, session_of) -> None:
    """下单即扣库存、建单、清购物车（REQ-009/031）。"""
    _, shop, dish = _shop(factory, stock=10)
    customer = _customer(factory)
    session = session_of(customer)
    cart_svc.add(customer.user_id, dish.dish_id, 2)

    order = order_svc.place_order(session, "REQ-A1", "南京市栖霞区仙林大道 163 号")

    assert order.status is OrderStatus.PENDING_PAYMENT
    assert order.payable_cents == 5400
    assert order.items[0].unit_price_cents_snapshot == 2500
    assert order.items[0].qty == 2
    assert order.payment_deadline_at == factory.clock.now() + timedelta(minutes=15)
    assert factory.stocks.get(shop.shop_id, dish.dish_id,
                              factory.clock.now().date()).qty == 8
    assert cart_svc.view(customer.user_id).is_empty is True


def test_place_order_price_snapshot_isolated_from_menu(factory, cart_svc, order_svc,
                                                       catalog, session_of) -> None:
    """下单后商家改价，订单明细单价不变（REQ-008 价格快照）。"""
    merchant, _, dish = _shop(factory, price_cents=2500)
    customer = _customer(factory)
    cart_svc.add(customer.user_id, dish.dish_id, 1)
    order = order_svc.place_order(session_of(customer), "REQ-A2", "地址")
    catalog.update_dish(session_of(merchant), dish.dish_id, price_cents=3000)

    reloaded = order_svc.detail(session_of(customer), order.order_id).order
    assert reloaded.items[0].unit_price_cents_snapshot == 2500
    assert catalog.dish(dish.dish_id).price_cents == 3000


def test_place_order_is_idempotent(factory, cart_svc, order_svc, session_of) -> None:
    """同一 request_no 重复提交：返回同一订单、库存只扣一次（REQ-021）。"""
    _, shop, dish = _shop(factory, stock=10)
    customer = _customer(factory)
    session = session_of(customer)
    cart_svc.add(customer.user_id, dish.dish_id, 2)

    first = order_svc.place_order(session, "REQ-IDEM", "地址")
    second = order_svc.place_order(session, "REQ-IDEM", "地址")

    assert first.order_id == second.order_id
    assert factory.orders.by_request_no("REQ-IDEM").order_id == first.order_id
    assert factory.stocks.get(shop.shop_id, dish.dish_id,
                              factory.clock.now().date()).qty == 8


def test_place_order_warns_stock_after_stock_changed(factory, cart_svc, order_svc,
                                                     catalog, session_of) -> None:
    """加购后库存被改小，下单被二次校验拦截，且不产生订单。"""
    merchant, shop, dish = _shop(factory, stock=5)
    customer = _customer(factory)
    session = session_of(customer)
    cart_svc.add(customer.user_id, dish.dish_id, 2)
    catalog.set_stock(session_of(merchant), dish.dish_id, 1)

    # 结算预检（build_view.warnings）抛 ValidationError；并发扣减竞态才由
    # place_order 事务内的 deduct 抛 BusinessRuleError，两种都视为库存不足拦截。
    with pytest.raises((ValidationError, BusinessRuleError), match="库存不足"):
        order_svc.place_order(session, "REQ-STOCK", "地址")

    assert factory.stocks.get(shop.shop_id, dish.dish_id,
                              factory.clock.now().date()).qty == 1
    assert factory.orders.by_request_no("REQ-STOCK") is None


def test_place_order_empty_cart_rejected(order_svc, session_of, factory) -> None:
    customer = _customer(factory)
    with pytest.raises(ValidationError, match="购物车是空的"):
        order_svc.place_order(session_of(customer), "REQ-EMPTY", "地址")


def test_place_order_requires_address(factory, cart_svc, order_svc, session_of) -> None:
    _, _, dish = _shop(factory)
    customer = _customer(factory)
    cart_svc.add(customer.user_id, dish.dish_id, 1)
    with pytest.raises(ValidationError, match="请填写配送地址"):
        order_svc.place_order(session_of(customer), "REQ-ADDR", "   ")


def test_place_order_requires_request_no(factory, cart_svc, order_svc, session_of) -> None:
    _, _, dish = _shop(factory)
    customer = _customer(factory)
    cart_svc.add(customer.user_id, dish.dish_id, 1)
    with pytest.raises(ValidationError, match="缺少下单请求号"):
        order_svc.place_order(session_of(customer), "", "地址")


def test_place_order_shop_closed_rejected(factory, cart_svc, order_svc, session_of) -> None:
    _, _, dish = _shop(factory, is_open=False)
    customer = _customer(factory)
    cart_svc.add(customer.user_id, dish.dish_id, 1)
    with pytest.raises(ValidationError, match="店铺当前休息中"):
        order_svc.place_order(session_of(customer), "REQ-CLOSED", "地址")


# ---------------------------------------------------------------------------
# 支付 / 取消 / 确认收货 / 评价
# ---------------------------------------------------------------------------


def _placed_order(factory, cart_svc, order_svc, session_of, *, qty: int = 1):
    _, shop, dish = _shop(factory)
    customer = _customer(factory)
    session = session_of(customer)
    cart_svc.add(customer.user_id, dish.dish_id, qty)
    order = order_svc.place_order(session, f"REQ-{customer.user_id}", "地址")
    return customer, session, shop, dish, order


def test_pay_success_moves_to_paid(factory, cart_svc, order_svc, session_of) -> None:
    _, session, _, _, order = _placed_order(factory, cart_svc, order_svc, session_of)

    paid = order_svc.pay(session, order.order_id, PaymentMethod.ALIPAY)

    assert paid.status is OrderStatus.PAID_WAITING_ACCEPT
    assert paid.payment_method is PaymentMethod.ALIPAY
    assert paid.paid_at is not None


def test_pay_gateway_failure_keeps_pending(factory, cart_svc, order_svc, session_of, pay) -> None:
    """支付网关失败：订单仍是待支付，可重试（REQ-010 异常路径）。"""
    _, session, _, _, order = _placed_order(factory, cart_svc, order_svc, session_of)
    pay.fail_next()

    with pytest.raises(PaymentError):
        order_svc.pay(session, order.order_id, PaymentMethod.ALIPAY)

    assert factory.orders.must_get(order.order_id).status is OrderStatus.PENDING_PAYMENT


def test_pay_twice_rejected(factory, cart_svc, order_svc, session_of) -> None:
    _, session, _, _, order = _placed_order(factory, cart_svc, order_svc, session_of)
    order_svc.pay(session, order.order_id, PaymentMethod.ALIPAY)

    with pytest.raises(BusinessRuleError, match="不能支付"):
        order_svc.pay(session, order.order_id, PaymentMethod.ALIPAY)


def test_pay_by_other_customer_denied(factory, cart_svc, order_svc, session_of) -> None:
    _, _, _, _, order = _placed_order(factory, cart_svc, order_svc, session_of)
    other = _customer(factory)

    with pytest.raises(PermissionDeniedError):
        order_svc.pay(session_of(other), order.order_id, PaymentMethod.ALIPAY)


def test_cancel_pending_restocks(factory, cart_svc, order_svc, session_of) -> None:
    """待支付取消：库存回补、无退款记录（REQ-016）。"""
    _, session, shop, dish, order = _placed_order(factory, cart_svc, order_svc,
                                                  session_of, qty=2)

    cancelled = order_svc.cancel(session, order.order_id, "不想要了")

    assert cancelled.status is OrderStatus.CANCELLED
    assert cancelled.cancel_reason == "不想要了"
    assert cancelled.cancelled_at is not None
    assert factory.stocks.get(shop.shop_id, dish.dish_id,
                              factory.clock.now().date()).qty == 10
    assert RefundRepository(factory.db).by_order(order.order_id) == []


def test_cancel_paid_creates_refund_and_restocks(factory, cart_svc, order_svc,
                                                 session_of) -> None:
    """已支付待接单取消：全额退款 + 回补，退款记录 restock=True（REQ-016/018）。"""
    _, session, shop, dish, order = _placed_order(factory, cart_svc, order_svc, session_of)
    order_svc.pay(session, order.order_id, PaymentMethod.WECHAT)

    cancelled = order_svc.cancel(session, order.order_id, "临时有事")

    assert cancelled.status is OrderStatus.CANCELLED
    refunds = RefundRepository(factory.db).by_order(order.order_id)
    assert len(refunds) == 1
    assert refunds[0].restock is True
    assert refunds[0].refund_type is RefundType.CANCEL_REFUND
    assert refunds[0].amount_cents == cancelled.payable_cents
    assert factory.stocks.get(shop.shop_id, dish.dish_id,
                              factory.clock.now().date()).qty == 10


def test_cancel_after_accept_rejected(factory, cart_svc, order_svc, session_of) -> None:
    _, session, _, _, order = _placed_order(factory, cart_svc, order_svc, session_of)
    order_svc.pay(session, order.order_id, PaymentMethod.ALIPAY)
    # 接单必须由本店商家走 flow 状态机（见 test_services_flow），此处直接改库
    # 模拟「已接单制作中」，验证顾客取消入口的拒绝逻辑。
    with factory.db.transaction():
        raw = factory.orders.must_get(order.order_id)
        raw.status = OrderStatus.ACCEPTED_COOKING
        factory.orders.save(raw)

    with pytest.raises(BusinessRuleError, match="不能直接取消"):
        order_svc.cancel(session, order.order_id, "反悔")


def test_confirm_receipt_completes(factory, order_svc, session_of) -> None:
    """已送达订单确认收货 → 已完成（REQ-022）。"""
    customer = _customer(factory)
    merchant, shop, dish = _shop(factory)
    order = factory.order(customer.user_id, shop.shop_id,
                          status=OrderStatus.DELIVERED,
                          items=[(dish, 1)])
    factory.save_order(order)

    completed = order_svc.confirm_receipt(session_of(customer), order.order_id)

    assert completed.status is OrderStatus.COMPLETED
    assert completed.completed_at is not None


def test_review_completed_order_once(factory, order_svc, session_of) -> None:
    customer = _customer(factory)
    merchant, shop, dish = _shop(factory)
    order = factory.order(customer.user_id, shop.shop_id,
                          status=OrderStatus.COMPLETED,
                          items=[(dish, 1)])
    factory.save_order(order)
    session = session_of(customer)

    review = order_svc.review(session, order.order_id, 5, "好吃，准时")
    assert review.level == 5
    assert review.content == "好吃，准时"
    with pytest.raises(BusinessRuleError, match="已评价过"):
        order_svc.review(session, order.order_id, 4)


def test_review_requires_completed_status(factory, cart_svc, order_svc, session_of) -> None:
    _, session, _, _, order = _placed_order(factory, cart_svc, order_svc, session_of)
    with pytest.raises(BusinessRuleError, match="订单完成后才能评价"):
        order_svc.review(session, order.order_id, 5)


def test_review_level_out_of_range(factory, order_svc, session_of) -> None:
    customer = _customer(factory)
    merchant, shop, dish = _shop(factory)
    order = factory.order(customer.user_id, shop.shop_id,
                          status=OrderStatus.COMPLETED,
                          items=[(dish, 1)])
    factory.save_order(order)
    with pytest.raises(ValidationError, match="1~5"):
        order_svc.review(session_of(customer), order.order_id, 0)


def test_order_lists_and_detail(factory, cart_svc, order_svc, session_of) -> None:
    """顾客/商家各自只看自己的订单，详情带操作时间线。"""
    customer, session, shop, dish, first = _placed_order(
        factory, cart_svc, order_svc, session_of
    )
    cart_svc.add(customer.user_id, dish.dish_id, 1)
    second = order_svc.place_order(session, "REQ-LIST-2", "地址")

    mine = order_svc.customer_orders(session)
    assert {order.order_id for order in mine} == {first.order_id, second.order_id}

    merchant = factory.users.by_id(shop.owner_id)
    assert {order.order_id for order in order_svc.shop_orders(session_of(merchant))} == {
        first.order_id,
        second.order_id,
    }
    detail = order_svc.detail(session, first.order_id)
    assert any(action == "创建订单" for _, action, _ in detail.timeline)
