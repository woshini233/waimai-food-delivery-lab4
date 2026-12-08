"""订单流转服务测试（M4，REQ-011/014~018/022）。

这是 11 状态状态机的服务层入口测试：合法/非法迁移、角色归属、退款回补分界、
改价自环、系统超时事件与 24 小时自动完成。
"""

from __future__ import annotations

import pytest

from waimai.domain.enums import (
    OrderEvent,
    OrderStatus,
    PaymentMethod,
    RefundType,
    Role,
)
from waimai.domain.errors import (
    BusinessRuleError,
    InvalidTransitionError,
    PermissionDeniedError,
)
from waimai.data.repositories import RefundRepository


def _shop(factory, *, stock: int = 10):
    merchant = factory.user(Role.MERCHANT)
    shop = factory.shop(merchant.user_id)
    dish = factory.dish(shop.shop_id, price_cents=2500)
    factory.stock(shop.shop_id, dish.dish_id, quantity=stock)
    return factory.users.by_id(merchant.user_id), shop, dish


def _placed(factory, cart_svc, order_svc, session_of, *, qty: int = 2):
    """顾客下单但未支付。"""
    merchant, shop, dish = _shop(factory)
    customer = factory.user(Role.CUSTOMER)
    session = session_of(customer)
    cart_svc.add(customer.user_id, dish.dish_id, qty)
    order = order_svc.place_order(session, f"REQ-{customer.user_id}", "地址")
    return merchant, customer, session, shop, dish, order


def _paid(factory, cart_svc, order_svc, session_of, *, qty: int = 2):
    """顾客下单并支付完成。"""
    merchant, customer, session, shop, dish, order = _placed(
        factory, cart_svc, order_svc, session_of, qty=qty
    )
    order_svc.pay(session, order.order_id, PaymentMethod.ALIPAY)
    return merchant, customer, session, shop, dish, order


def _stock(factory, shop, dish) -> int:
    line = factory.stocks.get(shop.shop_id, dish.dish_id, factory.clock.now().date())
    return line.qty if line else 0


def test_illegal_transition_rejected_before_mutation(
    factory, cart_svc, order_svc, flow_svc, session_of
) -> None:
    """待支付订单不能直接接单（REQ-014 非法转换）。"""
    merchant, _, _, _, _, order = _placed(factory, cart_svc, order_svc, session_of)
    with pytest.raises(InvalidTransitionError):
        flow_svc.transition(order.order_id, OrderEvent.ACCEPT, session_of(merchant))

    assert factory.orders.must_get(order.order_id).status is OrderStatus.PENDING_PAYMENT


def test_customer_cannot_accept(factory, cart_svc, order_svc, flow_svc, session_of) -> None:
    """角色权限：顾客没有接单权限（REQ-030 接口层防护）。"""
    _, customer, session, _, _, order = _paid(factory, cart_svc, order_svc, session_of)
    with pytest.raises(PermissionDeniedError):
        flow_svc.transition(order.order_id, OrderEvent.ACCEPT, session)


def test_other_merchant_cannot_accept(factory, cart_svc, order_svc, flow_svc, session_of) -> None:
    """归属校验：别的店商家即使有权限也不能接单。"""
    _, _, _, _, _, order = _paid(factory, cart_svc, order_svc, session_of)
    other_merchant, _, _ = _shop(factory)
    with pytest.raises(PermissionDeniedError):
        flow_svc.transition(order.order_id, OrderEvent.ACCEPT, session_of(other_merchant))


def test_accept_stamps_time_and_writes_log(factory, cart_svc, order_svc, flow_svc,
                                          session_of, logs) -> None:
    merchant, _, _, _, _, order = _paid(factory, cart_svc, order_svc, session_of)

    accepted = flow_svc.transition(order.order_id, OrderEvent.ACCEPT,
                                   session_of(merchant), note="商家接单")

    assert accepted.status is OrderStatus.ACCEPTED_COOKING
    assert accepted.accepted_at == factory.clock.now()
    timeline = logs.timeline(order.order_id)
    assert any(log.action == "商家接单" for log in timeline)


def test_mark_manufactured_sets_boundary_and_deadline(
    factory, cart_svc, order_svc, flow_svc, session_of
) -> None:
    """制作完成 = 库存回补分界 + 起算配送超时（REQ-013/018）。"""
    merchant, _, _, _, _, order = _paid(factory, cart_svc, order_svc, session_of)
    flow_svc.transition(order.order_id, OrderEvent.ACCEPT, session_of(merchant))

    done = flow_svc.transition(order.order_id, OrderEvent.MARK_MANUFACTURED,
                               session_of(merchant))

    assert done.status is OrderStatus.READY_TO_DISPATCH
    assert done.manufactured_at is not None
    assert done.dispatch_ready_at is not None
    assert done.should_restock_on_refund() is False


def test_refund_before_manufacture_restocks(factory, cart_svc, order_svc, flow_svc,
                                            session_of) -> None:
    """S3 同意退款：CANCEL_REFUND、restock=True、库存回到 10（REQ-017/018）。"""
    merchant, _, _, shop, dish, order = _paid(factory, cart_svc, order_svc, session_of)
    flow_svc.transition(order.order_id, OrderEvent.ACCEPT, session_of(merchant))
    assert _stock(factory, shop, dish) == 8

    refunding = flow_svc.transition(order.order_id, OrderEvent.REFUND_APPROVED,
                                    session_of(merchant), note="顾客申请退款")

    assert refunding.status is OrderStatus.REFUNDING
    records = RefundRepository(factory.db).by_order(order.order_id)
    assert len(records) == 1
    assert records[0].refund_type is RefundType.CANCEL_REFUND
    assert records[0].restock is True
    assert _stock(factory, shop, dish) == 10


def test_refund_after_manufacture_no_restock(factory, cart_svc, order_svc, flow_svc,
                                             session_of) -> None:
    """S4 已制作完成后退款：AFTERSALE_REFUND、restock=False、库存不回补（REQ-018）。"""
    merchant, _, _, shop, dish, order = _paid(factory, cart_svc, order_svc, session_of)
    flow_svc.transition(order.order_id, OrderEvent.ACCEPT, session_of(merchant))
    flow_svc.transition(order.order_id, OrderEvent.MARK_MANUFACTURED, session_of(merchant))
    before = _stock(factory, shop, dish)

    refunding = flow_svc.transition(order.order_id, OrderEvent.REFUND_APPROVED,
                                    session_of(merchant))

    assert refunding.status is OrderStatus.REFUNDING
    records = RefundRepository(factory.db).by_order(order.order_id)
    assert records[0].refund_type is RefundType.AFTERSALE_REFUND
    assert records[0].restock is False
    assert _stock(factory, shop, dish) == before


def test_refund_arrived_marks_refunded(factory, cart_svc, order_svc, flow_svc,
                                       session_of) -> None:
    """S9→S10：退款到账后记录 refunded=True（REQ-017）。"""
    merchant, _, _, _, _, order = _paid(factory, cart_svc, order_svc, session_of)
    flow_svc.transition(order.order_id, OrderEvent.ACCEPT, session_of(merchant))
    flow_svc.transition(order.order_id, OrderEvent.MARK_MANUFACTURED, session_of(merchant))
    flow_svc.transition(order.order_id, OrderEvent.REFUND_APPROVED, session_of(merchant))

    refunded = flow_svc.transition(order.order_id, OrderEvent.REFUND_ARRIVED,
                                   session_of(merchant))

    assert refunded.status is OrderStatus.REFUNDED
    assert refunded.refunded_at is not None
    assert RefundRepository(factory.db).by_order(order.order_id)[0].refunded is True


def test_price_change_confirmed_updates_payable_only(
    factory, cart_svc, order_svc, flow_svc, session_of
) -> None:
    """改价自环：S2→S2，只改应付金额，状态不变（REQ-015）。"""
    merchant, customer, session, _, _, order = _paid(factory, cart_svc, order_svc, session_of)
    order_svc.request_price_change(session_of(merchant), order.order_id, 6000, "加料")

    updated = flow_svc.transition(order.order_id, OrderEvent.PRICE_CHANGE_CONFIRMED,
                                  session, note="顾客同意补差")

    assert updated.status is OrderStatus.PAID_WAITING_ACCEPT
    assert updated.payable_cents == 6000
    assert order_svc.pending_price_change(order.order_id) is None


def test_timeout_unpaid_cancels_and_restocks(factory, cart_svc, order_svc, flow_svc, session_of) -> None:
    """系统事件 TIMEOUT_UNPAID：待支付超时自动取消并回补（REQ-014）。"""
    _, _, _, shop, dish, order = _placed(factory, cart_svc, order_svc, session_of)
    assert _stock(factory, shop, dish) == 8

    cancelled = flow_svc.transition(order.order_id, OrderEvent.TIMEOUT_UNPAID,
                                    None, note="15 分钟未支付")

    assert cancelled.status is OrderStatus.CANCELLED
    assert cancelled.cancelled_at is not None
    assert _stock(factory, shop, dish) == 10


def test_system_event_rejects_logged_in_actor(factory, cart_svc, order_svc, flow_svc,
                                              session_of) -> None:
    """系统事件只能由调度器以 actor=None 触发（REQ-014/030 接口层防冒充）。"""
    _, customer, session, _, _, order = _placed(factory, cart_svc, order_svc, session_of)

    with pytest.raises(PermissionDeniedError, match="系统事件"):
        flow_svc.transition(order.order_id, OrderEvent.TIMEOUT_UNPAID, session, "冒充系统")
    assert factory.orders.must_get(order.order_id).status is OrderStatus.PENDING_PAYMENT


def test_auto_complete_from_delivered(factory, flow_svc, session_of) -> None:
    """送达 24 小时由系统自动完成（REQ-022）。"""
    customer = factory.user(Role.CUSTOMER)
    merchant, shop, dish = _shop(factory)
    order = factory.order(customer.user_id, shop.shop_id,
                          status=OrderStatus.DELIVERED,
                          items=[(dish, 1)])
    factory.save_order(order)

    completed = flow_svc.transition(order.order_id, OrderEvent.AUTO_COMPLETE,
                                    None, note="送达超时自动完成")

    assert completed.status is OrderStatus.COMPLETED
    assert completed.completed_at is not None


def test_delivery_failed_moves_to_terminal(factory, cart_svc, order_svc, flow_svc, session_of) -> None:
    """S5 配送中上报失败 → S11 配送失败（REQ-020）。"""
    merchant, customer, session, shop, dish, order = _paid(factory, cart_svc, order_svc, session_of)
    courier = factory.user(Role.COURIER)
    with factory.db.transaction():
        raw = factory.orders.must_get(order.order_id)
        raw.status = OrderStatus.DISPATCHING
        raw.courier_id = courier.user_id
        factory.orders.save(raw)

    failed = flow_svc.transition(order.order_id, OrderEvent.DELIVERY_FAILED,
                                 session_of(courier), note="联系不上顾客")

    assert failed.status is OrderStatus.DELIVERY_FAILED


def test_get_respects_data_scope(factory, cart_svc, order_svc, flow_svc, session_of) -> None:
    """详情数据范围：本人/本店/本单，其余拒绝；管理员可看全部（REQ-028）。"""
    merchant, customer, session, shop, dish, order = _placed(
        factory, cart_svc, order_svc, session_of
    )
    assert flow_svc.get(order.order_id, session).order_id == order.order_id

    other_customer = factory.user(Role.CUSTOMER)
    with pytest.raises(PermissionDeniedError, match="无权查看"):
        flow_svc.get(order.order_id, session_of(other_customer))

    admin = factory.user(Role.ADMIN)
    assert flow_svc.get(order.order_id, session_of(admin)).order_id == order.order_id
    assert flow_svc.get(order.order_id, session_of(merchant)).order_id == order.order_id

    courier = factory.user(Role.COURIER)
    with factory.db.transaction():
        raw = factory.orders.must_get(order.order_id)
        raw.courier_id = courier.user_id
        factory.orders.save(raw)
    assert flow_svc.get(order.order_id, session_of(courier)).order_id == order.order_id

    other_courier = factory.user(Role.COURIER)
    with pytest.raises(PermissionDeniedError):
        flow_svc.get(order.order_id, session_of(other_courier))


def test_can_and_allowed_events(factory, cart_svc, order_svc, flow_svc, session_of) -> None:
    """按钮显隐依据：can/allowed_events 同时看状态与身份。"""
    merchant, customer, session, _, _, order = _placed(factory, cart_svc, order_svc, session_of)
    merchant_session = session_of(merchant)

    assert flow_svc.can(order.order_id, OrderEvent.PAY, session) is True
    assert flow_svc.can(order.order_id, OrderEvent.ACCEPT, merchant_session) is False
    events = flow_svc.allowed_events(factory.orders.must_get(order.order_id), session)
    assert OrderEvent.PAY in events
    assert OrderEvent.ACCEPT not in events

    order_svc.pay(session, order.order_id, PaymentMethod.ALIPAY)
    assert flow_svc.can(order.order_id, OrderEvent.ACCEPT, merchant_session) is True
    events = flow_svc.allowed_events(factory.orders.must_get(order.order_id), merchant_session)
    assert OrderEvent.ACCEPT in events
