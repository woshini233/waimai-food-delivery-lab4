"""超时调度器测试（M7 支撑，REQ-013/014/022）。

三类扫描：待支付超时取消并回补、待配送超时提醒商家（S4 自环）、
送达 24 小时自动完成；并验证阈值来自 system_config、单订单失败不影响其他订单。
"""

from __future__ import annotations

from datetime import timedelta

import pytest

from waimai.domain.enums import OrderStatus, Role
from waimai.domain.errors import WaimaiError


def _shop(factory, *, stock: int = 10):
    merchant = factory.user(Role.MERCHANT)
    shop = factory.shop(merchant.user_id)
    dish = factory.dish(shop.shop_id, price_cents=2500)
    factory.stock(shop.shop_id, dish.dish_id, quantity=stock)
    customer = factory.user(Role.CUSTOMER)
    return merchant, shop, dish, customer


def _stock(factory, shop, dish) -> int:
    line = factory.stocks.get(shop.shop_id, dish.dish_id, factory.clock.now().date())
    return line.qty if line else 0


def _pending_order(factory, cart_svc, order_svc, session_of):
    """真实链路下单（扣库存），订单处于「待支付」。"""
    merchant, shop, dish, customer = _shop(factory)
    session = session_of(customer)
    cart_svc.add(customer.user_id, dish.dish_id, 2)
    order = order_svc.place_order(session, f"REQ-{customer.user_id}", "地址")
    return merchant, shop, dish, customer, session, order


def _ready_order(factory, *, courier_id: str | None = None):
    merchant, shop, dish, customer = _shop(factory)
    order = factory.order(
        customer.user_id,
        shop.shop_id,
        status=OrderStatus.READY_TO_DISPATCH,
        items=[(dish, 1)],
        shop_name=shop.name,
    )
    order.manufactured_at = factory.clock.now()
    order.dispatch_ready_at = factory.clock.now()
    return factory.save_order(order)


def _delivered_order(factory):
    merchant, shop, dish, customer = _shop(factory)
    courier = factory.user(Role.COURIER)
    order = factory.order(
        customer.user_id,
        shop.shop_id,
        status=OrderStatus.DELIVERED,
        items=[(dish, 1)],
        shop_name=shop.name,
        courier_id=courier.user_id,
    )
    order.manufactured_at = factory.clock.now()
    order.delivered_at = factory.clock.now()
    return factory.save_order(order)


# ---------------------------------------------------------------------------
# 待支付超时
# ---------------------------------------------------------------------------


def test_unpaid_timeout_cancels_and_restocks(
    factory, clock, cart_svc, order_svc, scheduler, session_of
) -> None:
    _, shop, dish, _, _, order = _pending_order(factory, cart_svc, order_svc, session_of)
    assert _stock(factory, shop, dish) == 8
    clock.advance(minutes=16)

    messages = scheduler.scan()

    assert any("待支付超时" in message for message in messages)
    raw = factory.orders.must_get(order.order_id)
    assert raw.status is OrderStatus.CANCELLED
    assert raw.cancelled_at is not None
    assert _stock(factory, shop, dish) == 10


def test_unpaid_timeout_not_due(
    factory, clock, cart_svc, order_svc, scheduler, session_of
) -> None:
    _pending_order(factory, cart_svc, order_svc, session_of)
    clock.advance(minutes=10)

    assert scheduler.scan() == []


def test_scan_accepts_explicit_now(
    factory, cart_svc, order_svc, scheduler, session_of
) -> None:
    _, _, _, _, _, order = _pending_order(factory, cart_svc, order_svc, session_of)

    messages = scheduler.scan(now=factory.clock.now() + timedelta(minutes=16))

    assert any("待支付超时" in message for message in messages)
    assert factory.orders.must_get(order.order_id).status is OrderStatus.CANCELLED


def test_pay_timeout_follows_config(
    factory, clock, config_svc, cart_svc, order_svc, scheduler, session_of
) -> None:
    """管理员把待支付阈值改为 30 分钟后，新订单的截止时间随之延后。"""
    admin = factory.user(Role.ADMIN)
    config_svc.update(session_of(admin), "order.pay_timeout_minutes", 30)
    _, _, _, _, _, order = _pending_order(factory, cart_svc, order_svc, session_of)
    assert order.payment_deadline_at == factory.clock.now() + timedelta(minutes=30)

    clock.advance(minutes=20)
    assert scheduler.scan() == []
    clock.advance(minutes=11)
    messages = scheduler.scan()
    assert factory.orders.must_get(order.order_id).status is OrderStatus.CANCELLED, messages


def test_single_failure_does_not_block_other_orders(
    factory, clock, cart_svc, order_svc, scheduler, session_of, monkeypatch
) -> None:
    _, _, _, _, _, first = _pending_order(factory, cart_svc, order_svc, session_of)
    _, _, _, _, _, second = _pending_order(factory, cart_svc, order_svc, session_of)
    clock.advance(minutes=16)
    original = scheduler._flow.transition

    def flaky(order_id, event, actor=None, note=""):
        if order_id == first.order_id:
            raise WaimaiError("模拟取消失败")
        return original(order_id, event, actor, note)

    monkeypatch.setattr(scheduler._flow, "transition", flaky)
    messages = scheduler.scan()

    assert len(messages) == 2
    assert any("失败" in message for message in messages)
    assert factory.orders.must_get(first.order_id).status is OrderStatus.PENDING_PAYMENT
    assert factory.orders.must_get(second.order_id).status is OrderStatus.CANCELLED


# ---------------------------------------------------------------------------
# 超时无骑手提醒
# ---------------------------------------------------------------------------


def test_no_courier_timeout_reminds_once(factory, clock, scheduler) -> None:
    order = _ready_order(factory)
    clock.advance(minutes=16)

    messages = scheduler.scan()

    assert any("已提醒商家" in message for message in messages)
    raw = factory.orders.must_get(order.order_id)
    assert raw.status is OrderStatus.READY_TO_DISPATCH


def test_no_courier_reminder_is_persisted_and_not_repeated(factory, clock, scheduler) -> None:
    """超时提醒必须落库且只提醒一次（REV-124 修复 flow_service 覆盖提醒时间戳的缺陷）。"""
    order = _ready_order(factory)
    clock.advance(minutes=16)

    scheduler.scan()

    raw = factory.orders.must_get(order.order_id)
    assert raw.dispatch_timeout_notified_at == clock.now()
    assert scheduler.scan() == []


def test_no_courier_not_due(factory, clock, scheduler) -> None:
    _ready_order(factory)
    clock.advance(minutes=10)

    assert scheduler.scan() == []


# ---------------------------------------------------------------------------
# 送达自动完成
# ---------------------------------------------------------------------------


def test_auto_complete_after_24_hours(factory, clock, scheduler) -> None:
    order = _delivered_order(factory)
    clock.advance(hours=25)

    messages = scheduler.scan()

    assert any("自动确认完成" in message for message in messages)
    raw = factory.orders.must_get(order.order_id)
    assert raw.status is OrderStatus.COMPLETED
    assert raw.completed_at == clock.now()


def test_auto_complete_not_due(factory, clock, scheduler) -> None:
    _delivered_order(factory)
    clock.advance(hours=23)

    assert scheduler.scan() == []


def test_stop_without_timer_is_safe(scheduler) -> None:
    scheduler.stop()
    assert scheduler._timer is None
