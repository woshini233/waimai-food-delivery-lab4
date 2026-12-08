"""售后与纠纷服务测试（M6，REQ-016~020）。

覆盖退款申请/审批/到账（含回补分界）、处理中退款的数据范围，
以及纠纷上报、可见范围与平台裁决（责任方、追偿/补贴、重复裁决）。
"""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import pytest

from waimai.data.repositories import RefundRepository
from waimai.domain.entities import RefundRecord
from waimai.domain.enums import (
    DisputeLiableParty,
    OrderStatus,
    RefundType,
    Role,
)
from waimai.domain.errors import (
    BusinessRuleError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)


def _scene(
    factory,
    status: OrderStatus = OrderStatus.ACCEPTED_COOKING,
    *,
    manufactured: bool = False,
    with_courier: bool = False,
) -> SimpleNamespace:
    """商家 + 店铺 + 菜 + 顾客 + 指定状态订单（可选配送员归属）。"""
    merchant = factory.user(Role.MERCHANT)
    shop = factory.shop(merchant.user_id)
    dish = factory.dish(shop.shop_id, price_cents=2500)
    factory.stock(shop.shop_id, dish.dish_id, quantity=10)
    customer = factory.user(Role.CUSTOMER)
    courier = factory.user(Role.COURIER)
    order = factory.order(
        customer.user_id,
        shop.shop_id,
        status=status,
        items=[(dish, 2)],
        shop_name=shop.name,
        paid_at=factory.clock.now(),
        courier_id=courier.user_id if with_courier else None,
    )
    if manufactured:
        order.manufactured_at = factory.clock.now()
    if with_courier:
        order.dispatch_ready_at = factory.clock.now()
    order = factory.save_order(order)
    return SimpleNamespace(
        merchant=merchant,
        shop=shop,
        dish=dish,
        customer=customer,
        courier=courier,
        order=order,
    )


def _stock(factory, scene) -> int:
    line = factory.stocks.get(
        scene.shop.shop_id, scene.dish.dish_id, factory.clock.now().date()
    )
    return line.qty if line else 0


def _log(factory, scene):
    return RefundRepository(factory.db).by_order(scene.order.order_id)


# ---------------------------------------------------------------------------
# 退款申请
# ---------------------------------------------------------------------------


def test_request_refund_writes_policy_log(
    factory, aftersale_svc, session_of, logs
) -> None:
    scene = _scene(factory)

    returned = aftersale_svc.request_refund(
        session_of(scene.customer), scene.order.order_id, "不想吃了"
    )

    assert returned.order_id == scene.order.order_id
    timeline = logs.timeline(scene.order.order_id)
    entry = next(log for log in timeline if log.action == "申请退款")
    assert "尚未标记制作完成" in entry.detail
    assert "不想吃了" in entry.detail


def test_request_refund_after_manufacture_mentions_no_restock(
    factory, aftersale_svc, session_of, logs
) -> None:
    scene = _scene(factory, OrderStatus.READY_TO_DISPATCH, manufactured=True)

    aftersale_svc.request_refund(session_of(scene.customer), scene.order.order_id, "有异物")

    entry = next(log for log in logs.timeline(scene.order.order_id) if log.action == "申请退款")
    assert "已标记制作完成" in entry.detail


def test_request_refund_requires_reason(factory, aftersale_svc, session_of) -> None:
    scene = _scene(factory)

    with pytest.raises(ValidationError, match="退款原因"):
        aftersale_svc.request_refund(session_of(scene.customer), scene.order.order_id, " ")


def test_request_refund_rejects_non_refundable_status(
    factory, aftersale_svc, session_of
) -> None:
    scene = _scene(factory, OrderStatus.PAID_WAITING_ACCEPT)

    with pytest.raises(BusinessRuleError, match="不能申请退款"):
        aftersale_svc.request_refund(session_of(scene.customer), scene.order.order_id, "改主意")


def test_request_refund_other_customer_denied(
    factory, aftersale_svc, session_of
) -> None:
    scene = _scene(factory)
    other = factory.user(Role.CUSTOMER)

    with pytest.raises(PermissionDeniedError, match="无权查看该订单"):
        aftersale_svc.request_refund(session_of(other), scene.order.order_id, "不是我点的")


# ---------------------------------------------------------------------------
# 退款审批 / 到账
# ---------------------------------------------------------------------------


def test_approve_refund_before_manufacture_restocks(
    factory, aftersale_svc, session_of
) -> None:
    scene = _scene(factory)

    order = aftersale_svc.approve_refund(
        session_of(scene.merchant), scene.order.order_id
    )

    assert order.status is OrderStatus.REFUNDING
    records = _log(factory, scene)
    assert len(records) == 1
    assert records[0].refund_type is RefundType.CANCEL_REFUND
    assert records[0].restock is True
    assert _stock(factory, scene) == 12


def test_approve_refund_after_manufacture_no_restock(
    factory, aftersale_svc, session_of
) -> None:
    scene = _scene(factory, OrderStatus.READY_TO_DISPATCH, manufactured=True)
    before = _stock(factory, scene)

    order = aftersale_svc.approve_refund(
        session_of(scene.merchant), scene.order.order_id
    )

    assert order.status is OrderStatus.REFUNDING
    records = _log(factory, scene)
    assert records[0].refund_type is RefundType.AFTERSALE_REFUND
    assert records[0].restock is False
    assert _stock(factory, scene) == before


def test_approve_refund_other_shop_denied(factory, aftersale_svc, session_of) -> None:
    scene = _scene(factory)
    other = factory.user(Role.MERCHANT)
    factory.shop(other.user_id, name="别家店")

    with pytest.raises(PermissionDeniedError, match="无权查看该订单"):
        aftersale_svc.approve_refund(session_of(other), scene.order.order_id)


def test_approve_refund_customer_denied(factory, aftersale_svc, session_of) -> None:
    scene = _scene(factory)

    with pytest.raises(PermissionDeniedError):
        aftersale_svc.approve_refund(session_of(scene.customer), scene.order.order_id)


def test_mark_refund_arrived_by_admin(
    factory, aftersale_svc, session_of
) -> None:
    scene = _scene(factory, OrderStatus.REFUNDING)
    with factory.db.transaction():
        RefundRepository(factory.db).create(
            RefundRecord(
                refund_id="RF-1",
                order_id=scene.order.order_id,
                amount_cents=scene.order.payable_cents,
                refund_type=RefundType.AFTERSALE_REFUND,
                reason="协商退款",
                restock=False,
                created_at=factory.clock.now(),
            )
        )
    admin = factory.user(Role.ADMIN)

    order = aftersale_svc.mark_refund_arrived(session_of(admin), scene.order.order_id)

    assert order.status is OrderStatus.REFUNDED
    records = _log(factory, scene)
    assert records[0].refunded is True
    assert records[0].arrived_at == factory.clock.now()


def test_mark_refund_arrived_merchant_denied(
    factory, aftersale_svc, session_of
) -> None:
    scene = _scene(factory, OrderStatus.REFUNDING)

    with pytest.raises(PermissionDeniedError, match="仅平台管理员"):
        aftersale_svc.mark_refund_arrived(
            session_of(scene.merchant), scene.order.order_id
        )


def test_mark_refund_arrived_unknown_order(
    factory, aftersale_svc, session_of
) -> None:
    admin = factory.user(Role.ADMIN)

    with pytest.raises(NotFoundError):
        aftersale_svc.mark_refund_arrived(session_of(admin), "OD-NOT-EXIST")


def test_pending_refunds_scope(factory, aftersale_svc, session_of) -> None:
    first = _scene(factory, OrderStatus.REFUNDING)
    second = _scene(factory, OrderStatus.REFUNDING)
    with factory.db.transaction():
        repo = RefundRepository(factory.db)
        repo.create(
            RefundRecord(
                refund_id="RF-1",
                order_id=first.order.order_id,
                amount_cents=first.order.payable_cents,
                refund_type=RefundType.CANCEL_REFUND,
                reason="取消",
                restock=True,
                created_at=factory.clock.now(),
            )
        )
        repo.create(
            RefundRecord(
                refund_id="RF-2",
                order_id=second.order.order_id,
                amount_cents=second.order.payable_cents,
                refund_type=RefundType.AFTERSALE_REFUND,
                reason="售后",
                restock=False,
                created_at=factory.clock.now(),
            )
        )
    admin = factory.user(Role.ADMIN)

    assert len(aftersale_svc.pending_refunds(session_of(admin))) == 2
    assert [
        record.refund_id
        for record in aftersale_svc.pending_refunds(session_of(first.merchant))
    ] == ["RF-1"]
    with pytest.raises(PermissionDeniedError):
        aftersale_svc.pending_refunds(session_of(first.customer))


# ---------------------------------------------------------------------------
# 纠纷上报与列表
# ---------------------------------------------------------------------------


def test_raise_dispute_creates_pending_record(
    factory, aftersale_svc, session_of, logs
) -> None:
    scene = _scene(factory, OrderStatus.DELIVERED, manufactured=True, with_courier=True)

    dispute = aftersale_svc.raise_dispute(
        session_of(scene.customer), scene.order.order_id, "餐洒了"
    )

    assert dispute.status == "待处理"
    assert dispute.dispute_type == "配送失败"
    assert dispute.complainant_id == scene.customer.user_id
    assert any(log.action == "dispute.raise" for log in logs.timeline(scene.order.order_id))


def test_raise_dispute_validates_input(factory, aftersale_svc, session_of) -> None:
    scene = _scene(factory, OrderStatus.DELIVERED, with_courier=True)

    with pytest.raises(ValidationError, match="纠纷说明"):
        aftersale_svc.raise_dispute(session_of(scene.customer), scene.order.order_id, "")
    with pytest.raises(ValidationError, match="纠纷类型"):
        aftersale_svc.raise_dispute(
            session_of(scene.customer),
            scene.order.order_id,
            "理由",
            dispute_type="不存在的类型",
        )


def test_raise_dispute_outside_scope_denied(
    factory, aftersale_svc, session_of
) -> None:
    scene = _scene(factory, OrderStatus.DELIVERED, with_courier=True)
    other = factory.user(Role.CUSTOMER)

    with pytest.raises(PermissionDeniedError):
        aftersale_svc.raise_dispute(session_of(other), scene.order.order_id, "无关")


def test_list_disputes_respects_scope(factory, aftersale_svc, session_of) -> None:
    mine = _scene(factory, OrderStatus.DELIVERED, with_courier=True)
    other = _scene(factory, OrderStatus.DELIVERED, with_courier=True)
    first = aftersale_svc.raise_dispute(
        session_of(mine.customer), mine.order.order_id, "洒餐"
    )
    aftersale_svc.raise_dispute(
        session_of(other.customer), other.order.order_id, "少送"
    )
    admin = factory.user(Role.ADMIN)

    assert len(aftersale_svc.list_disputes(session_of(admin))) == 2
    assert [
        dispute.dispute_id
        for dispute in aftersale_svc.list_disputes(session_of(mine.customer))
    ] == [first.dispute_id]
    assert len(aftersale_svc.list_disputes(session_of(mine.merchant))) == 1
    assert [d.dispute_id for d in aftersale_svc.list_disputes(
        session_of(mine.courier)
    )] == [first.dispute_id]
    assert aftersale_svc.list_disputes(session_of(admin), status="已处理") == []


# ---------------------------------------------------------------------------
# 纠纷裁决
# ---------------------------------------------------------------------------


def _dispute(factory, aftersale_svc, session_of, **kwargs):
    scene = _scene(factory, OrderStatus.DELIVERED, manufactured=True, with_courier=True)
    dispute = aftersale_svc.raise_dispute(
        session_of(scene.customer), scene.order.order_id, "餐品损坏"
    )
    return scene, dispute


def test_judge_dispute_success(factory, aftersale_svc, session_of, logs) -> None:
    scene, dispute = _dispute(factory, aftersale_svc, session_of)
    admin = factory.user(Role.ADMIN)

    judged = aftersale_svc.judge_dispute(
        session_of(admin), dispute.dispute_id, DisputeLiableParty.MERCHANT, 1000, 200, "商家责任"
    )

    assert judged.status == "已处理"
    assert judged.liable_party is DisputeLiableParty.MERCHANT
    assert judged.compensation_cents == 1000
    assert judged.subsidy_cents == 200
    assert judged.judged_by == admin.user_id
    assert judged.judged_at == factory.clock.now()
    assert any(log.action == "dispute.judge" for log in logs.timeline(scene.order.order_id))


def test_judge_dispute_accepts_chinese_party(
    factory, aftersale_svc, session_of
) -> None:
    _, dispute = _dispute(factory, aftersale_svc, session_of)
    admin = factory.user(Role.ADMIN)

    judged = aftersale_svc.judge_dispute(
        session_of(admin), dispute.dispute_id, "商家", 0, 0, "无追偿"
    )

    assert judged.liable_party is DisputeLiableParty.MERCHANT


def test_judge_dispute_requires_admin(factory, aftersale_svc, session_of) -> None:
    scene, dispute = _dispute(factory, aftersale_svc, session_of)

    with pytest.raises(PermissionDeniedError):
        aftersale_svc.judge_dispute(
            session_of(scene.merchant), dispute.dispute_id, DisputeLiableParty.MERCHANT, 0, 0, ""
        )


def test_judge_dispute_unknown_id(factory, aftersale_svc, session_of) -> None:
    admin = factory.user(Role.ADMIN)

    with pytest.raises(NotFoundError, match="纠纷不存在"):
        aftersale_svc.judge_dispute(
            session_of(admin), "9999", DisputeLiableParty.MERCHANT, 0, 0, ""
        )


def test_judge_dispute_twice_rejected(factory, aftersale_svc, session_of) -> None:
    _, dispute = _dispute(factory, aftersale_svc, session_of)
    admin = factory.user(Role.ADMIN)
    session = session_of(admin)
    aftersale_svc.judge_dispute(session, dispute.dispute_id, "商家", 0, 0, "")

    with pytest.raises(BusinessRuleError, match="已裁决"):
        aftersale_svc.judge_dispute(session, dispute.dispute_id, "顾客", 0, 0, "")


def test_judge_dispute_validates_amounts_and_party(
    factory, aftersale_svc, session_of
) -> None:
    _, dispute = _dispute(factory, aftersale_svc, session_of)
    admin = session_of(factory.user(Role.ADMIN))

    with pytest.raises(ValidationError, match="不能为负"):
        aftersale_svc.judge_dispute(admin, dispute.dispute_id, "商家", -1, 0, "")
    with pytest.raises(ValidationError, match="不能超过"):
        aftersale_svc.judge_dispute(admin, dispute.dispute_id, "商家", 999999, 0, "")
    with pytest.raises(ValidationError, match="未知的责任方"):
        aftersale_svc.judge_dispute(admin, dispute.dispute_id, "外星人", 0, 0, "")
