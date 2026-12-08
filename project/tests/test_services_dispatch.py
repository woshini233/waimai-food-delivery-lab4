"""配送调度服务测试（M5，REQ-012/019/020）。

覆盖抢单池可见性、抢单/指派的前置条件（在线、在途上限、状态、归属）、
送达与配送失败上报，以及「配送记录与订单状态同事务」的回滚行为。
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from waimai.data.repositories import DeliveryRepository
from waimai.domain.enums import OrderStatus, Role
from waimai.domain.errors import (
    BusinessRuleError,
    InvalidTransitionError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)


def _scene(factory, *, online: bool = True) -> SimpleNamespace:
    """商家 + 店铺 + 菜 + 顾客 + 一个「待配送」订单 + 配送员。"""
    merchant = factory.user(Role.MERCHANT)
    shop = factory.shop(merchant.user_id)
    dish = factory.dish(shop.shop_id)
    factory.stock(shop.shop_id, dish.dish_id, quantity=10)
    customer = factory.user(Role.CUSTOMER)
    courier = factory.user(Role.COURIER, online=online)
    order = _ready(factory, customer, shop, dish)
    return SimpleNamespace(
        merchant=merchant,
        shop=shop,
        dish=dish,
        customer=customer,
        courier=courier,
        order=order,
    )


def _ready(factory, customer, shop, dish, *, courier_id: str | None = None):
    """构造并落库一张「待配送」订单。"""
    order = factory.order(
        customer.user_id,
        shop.shop_id,
        status=OrderStatus.READY_TO_DISPATCH,
        items=[(dish, 1)],
        shop_name=shop.name,
        courier_id=courier_id,
    )
    order.manufactured_at = factory.clock.now()
    order.dispatch_ready_at = factory.clock.now()
    return factory.save_order(order)


def _delivery(db, order_id: str):
    return DeliveryRepository(db).by_order(order_id)


# ---------------------------------------------------------------------------
# 抢单池与查询
# ---------------------------------------------------------------------------


def test_pool_visible_to_courier_and_merchant(
    factory, dispatch_svc, session_of
) -> None:
    scene = _scene(factory)

    assert [order.order_id for order in dispatch_svc.pool(session_of(scene.courier))] == [
        scene.order.order_id
    ]
    assert [order.order_id for order in dispatch_svc.pool(session_of(scene.merchant))] == [
        scene.order.order_id
    ]


def test_pool_denied_to_customer(factory, dispatch_svc, session_of) -> None:
    scene = _scene(factory)

    with pytest.raises(PermissionDeniedError, match="无权查看抢单池"):
        dispatch_svc.pool(session_of(scene.customer))


def test_pool_excludes_assigned_order(factory, dispatch_svc, session_of) -> None:
    """已被接走的订单不再出现在抢单池。"""
    scene = _scene(factory)
    with factory.db.transaction():
        raw = factory.orders.must_get(scene.order.order_id)
        raw.status = OrderStatus.DISPATCHING
        raw.courier_id = scene.courier.user_id
        factory.orders.save(raw)

    assert dispatch_svc.pool(session_of(scene.courier)) == []


def test_my_active_requires_courier(factory, dispatch_svc, session_of) -> None:
    scene = _scene(factory)

    assert dispatch_svc.my_active(session_of(scene.courier)) == []
    with pytest.raises(PermissionDeniedError):
        dispatch_svc.my_active(session_of(scene.merchant))


# ---------------------------------------------------------------------------
# 抢单
# ---------------------------------------------------------------------------


def test_grab_success_binds_courier_and_record(
    factory, dispatch_svc, session_of
) -> None:
    scene = _scene(factory)

    order = dispatch_svc.grab(session_of(scene.courier), scene.order.order_id)

    assert order.status is OrderStatus.DISPATCHING
    assert order.courier_id == scene.courier.user_id
    record = _delivery(factory.db, order.order_id)
    assert record is not None
    assert record.assign_type == "抢单"
    assert record.status == "配送中"
    assert record.picked_up_at == factory.clock.now()
    assert order.order_id in [
        item.order_id for item in dispatch_svc.my_active(session_of(scene.courier))
    ]


def test_grab_requires_online(factory, dispatch_svc, session_of) -> None:
    scene = _scene(factory, online=False)

    with pytest.raises(BusinessRuleError, match="在线状态"):
        dispatch_svc.grab(session_of(scene.courier), scene.order.order_id)


def test_grab_rejects_order_not_ready(factory, dispatch_svc, session_of) -> None:
    scene = _scene(factory)
    with factory.db.transaction():
        raw = factory.orders.must_get(scene.order.order_id)
        raw.status = OrderStatus.PAID_WAITING_ACCEPT
        factory.orders.save(raw)

    with pytest.raises(BusinessRuleError, match="不能接单"):
        dispatch_svc.grab(session_of(scene.courier), scene.order.order_id)


def test_grab_rejects_taken_order(factory, dispatch_svc, session_of) -> None:
    scene = _scene(factory)
    other = factory.user(Role.COURIER)
    with factory.db.transaction():
        raw = factory.orders.must_get(scene.order.order_id)
        raw.courier_id = other.user_id
        factory.orders.save(raw)

    with pytest.raises(BusinessRuleError, match="已被其他配送员接走"):
        dispatch_svc.grab(session_of(scene.courier), scene.order.order_id)


def test_grab_rejects_at_active_limit(factory, dispatch_svc, session_of) -> None:
    scene = _scene(factory)
    for _ in range(3):
        _ready(factory, scene.customer, scene.shop, scene.dish,
               courier_id=scene.courier.user_id)

    with pytest.raises(BusinessRuleError, match="上限"):
        dispatch_svc.grab(session_of(scene.courier), scene.order.order_id)


def test_grab_customer_denied(factory, dispatch_svc, session_of) -> None:
    scene = _scene(factory)

    with pytest.raises(PermissionDeniedError):
        dispatch_svc.grab(session_of(scene.customer), scene.order.order_id)


def test_grab_unknown_order_raises(factory, dispatch_svc, session_of) -> None:
    scene = _scene(factory)

    with pytest.raises(NotFoundError):
        dispatch_svc.grab(session_of(scene.courier), "OD-NOT-EXIST")


def test_grab_rolls_back_when_transition_fails(
    factory, dispatch_svc, session_of, monkeypatch
) -> None:
    """状态迁移失败时，骑手归属与配送记录都不应落库。"""
    scene = _scene(factory)

    def boom(*_args, **_kwargs):
        raise BusinessRuleError("模拟状态迁移失败")

    monkeypatch.setattr(dispatch_svc._flow, "transition", boom)
    with pytest.raises(BusinessRuleError, match="模拟"):
        dispatch_svc.grab(session_of(scene.courier), scene.order.order_id)

    raw = factory.orders.must_get(scene.order.order_id)
    assert raw.status is OrderStatus.READY_TO_DISPATCH
    assert raw.courier_id is None
    assert _delivery(factory.db, raw.order_id) is None


# ---------------------------------------------------------------------------
# 指派
# ---------------------------------------------------------------------------


def test_assign_by_merchant(factory, dispatch_svc, session_of) -> None:
    scene = _scene(factory)

    order = dispatch_svc.assign(
        session_of(scene.merchant), scene.order.order_id, scene.courier.user_id
    )

    assert order.status is OrderStatus.DISPATCHING
    assert order.courier_id == scene.courier.user_id
    record = _delivery(factory.db, order.order_id)
    assert record is not None
    assert record.assign_type == "派单"


def test_assign_other_shop_denied(factory, dispatch_svc, session_of) -> None:
    scene = _scene(factory)
    other = factory.user(Role.MERCHANT)
    factory.shop(other.user_id, name="另一家店")

    with pytest.raises(PermissionDeniedError, match="本店订单"):
        dispatch_svc.assign(
            session_of(other), scene.order.order_id, scene.courier.user_id
        )


def test_assign_unknown_courier(factory, dispatch_svc, session_of) -> None:
    scene = _scene(factory)

    with pytest.raises(NotFoundError, match="配送员不存在"):
        dispatch_svc.assign(session_of(scene.merchant), scene.order.order_id, "9999")


def test_assign_offline_courier(factory, dispatch_svc, session_of) -> None:
    scene = _scene(factory, online=False)

    with pytest.raises(BusinessRuleError, match="在线状态"):
        dispatch_svc.assign(
            session_of(scene.merchant), scene.order.order_id, scene.courier.user_id
        )


def test_assign_dispatched_order_rejected(factory, dispatch_svc, session_of) -> None:
    scene = _scene(factory)
    dispatch_svc.grab(session_of(scene.courier), scene.order.order_id)

    with pytest.raises(BusinessRuleError, match="不能接单"):
        dispatch_svc.assign(
            session_of(scene.merchant), scene.order.order_id, scene.courier.user_id
        )


# ---------------------------------------------------------------------------
# 送达 / 失败上报 / 历史
# ---------------------------------------------------------------------------


def test_deliver_success(factory, dispatch_svc, session_of) -> None:
    scene = _scene(factory)
    dispatch_svc.grab(session_of(scene.courier), scene.order.order_id)

    order = dispatch_svc.deliver(session_of(scene.courier), scene.order.order_id)

    assert order.status is OrderStatus.DELIVERED
    assert order.delivered_at == factory.clock.now()
    record = _delivery(factory.db, order.order_id)
    assert record is not None
    assert record.status == "已送达"
    assert record.delivered_at == factory.clock.now()


def test_deliver_other_courier_denied(factory, dispatch_svc, session_of) -> None:
    scene = _scene(factory)
    dispatch_svc.grab(session_of(scene.courier), scene.order.order_id)
    other = factory.user(Role.COURIER)

    with pytest.raises(PermissionDeniedError):
        dispatch_svc.deliver(session_of(other), scene.order.order_id)


def test_deliver_wrong_state_rejected(factory, dispatch_svc, session_of) -> None:
    scene = _scene(factory)
    with factory.db.transaction():
        raw = factory.orders.must_get(scene.order.order_id)
        raw.courier_id = scene.courier.user_id
        factory.orders.save(raw)

    with pytest.raises(InvalidTransitionError):
        dispatch_svc.deliver(session_of(scene.courier), scene.order.order_id)


def test_report_failure_requires_reason(factory, dispatch_svc, session_of) -> None:
    scene = _scene(factory)
    dispatch_svc.grab(session_of(scene.courier), scene.order.order_id)

    with pytest.raises(ValidationError, match="原因"):
        dispatch_svc.report_failure(session_of(scene.courier), scene.order.order_id, "  ")


def test_report_failure_success(factory, dispatch_svc, session_of) -> None:
    scene = _scene(factory)
    dispatch_svc.grab(session_of(scene.courier), scene.order.order_id)

    order = dispatch_svc.report_failure(
        session_of(scene.courier), scene.order.order_id, "联系不上顾客"
    )

    assert order.status is OrderStatus.DELIVERY_FAILED
    record = _delivery(factory.db, order.order_id)
    assert record is not None
    assert record.status == "配送失败"
    assert record.fail_reason == "联系不上顾客"


def test_history_lists_courier_orders(factory, dispatch_svc, session_of) -> None:
    scene = _scene(factory)
    dispatch_svc.grab(session_of(scene.courier), scene.order.order_id)
    dispatch_svc.deliver(session_of(scene.courier), scene.order.order_id)

    history = dispatch_svc.history(session_of(scene.courier))

    assert [order.order_id for order in history] == [scene.order.order_id]
    with pytest.raises(PermissionDeniedError):
        dispatch_svc.history(session_of(scene.customer))
