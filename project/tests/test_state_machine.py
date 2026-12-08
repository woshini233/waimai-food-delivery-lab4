"""状态机全矩阵测试（REQ-014，测试计划 T-SM/矩阵 176 格）。

矩阵口径：11 个状态 × 16 个事件 = 176 格，其中 18 个事件级合法格
（15 条状态间转换，``S1→S8``/``S2→S8`` 各承载 2 个事件，另含 2 条自环）。

本文件的期望表 :data:`LEGAL` 是**独立于实现手写**的：不从 ``TRANSITIONS`` 反推，
这样「实现少写一条 / 写错目标状态」才会被测出来。
"""

from __future__ import annotations

from datetime import datetime

import pytest

from waimai.domain.entities import Order
from waimai.domain.enums import OrderEvent, OrderStatus
from waimai.domain.errors import BusinessRuleError, InvalidTransitionError
from waimai.domain.state_machine import (
    INITIAL_STATUS,
    TRANSITIONS,
    OrderStateMachine,
)

NOW = datetime(2026, 1, 1, 10, 0, 0)

#: 手工整理的 18 个合法格：``(源状态, 事件) -> 目标状态``（依据实验二状态图 + REQ-014）
LEGAL: dict[tuple[OrderStatus, OrderEvent], OrderStatus] = {
    # S1 待支付
    (OrderStatus.PENDING_PAYMENT, OrderEvent.PAY): OrderStatus.PAID_WAITING_ACCEPT,
    (OrderStatus.PENDING_PAYMENT, OrderEvent.TIMEOUT_UNPAID): OrderStatus.CANCELLED,
    (OrderStatus.PENDING_PAYMENT, OrderEvent.CANCEL_BY_CUSTOMER): OrderStatus.CANCELLED,
    # S2 已支付待接单
    (OrderStatus.PAID_WAITING_ACCEPT, OrderEvent.ACCEPT): OrderStatus.ACCEPTED_COOKING,
    (OrderStatus.PAID_WAITING_ACCEPT, OrderEvent.CANCEL_BEFORE_ACCEPT):
        OrderStatus.CANCELLED,
    (OrderStatus.PAID_WAITING_ACCEPT, OrderEvent.REJECT): OrderStatus.CANCELLED,
    (OrderStatus.PAID_WAITING_ACCEPT, OrderEvent.PRICE_CHANGE_CONFIRMED):
        OrderStatus.PAID_WAITING_ACCEPT,  # 自环 1：改价
    # S3 已接单制作中
    (OrderStatus.ACCEPTED_COOKING, OrderEvent.MARK_MANUFACTURED):
        OrderStatus.READY_TO_DISPATCH,
    (OrderStatus.ACCEPTED_COOKING, OrderEvent.REFUND_APPROVED): OrderStatus.REFUNDING,
    # S4 待配送
    (OrderStatus.READY_TO_DISPATCH, OrderEvent.START_DELIVERY): OrderStatus.DISPATCHING,
    (OrderStatus.READY_TO_DISPATCH, OrderEvent.REFUND_APPROVED): OrderStatus.REFUNDING,
    (OrderStatus.READY_TO_DISPATCH, OrderEvent.TIMEOUT_NO_COURIER):
        OrderStatus.READY_TO_DISPATCH,  # 自环 2：超时未接单提醒
    # S5 配送中
    (OrderStatus.DISPATCHING, OrderEvent.DELIVERED): OrderStatus.DELIVERED,
    (OrderStatus.DISPATCHING, OrderEvent.REFUND_APPROVED): OrderStatus.REFUNDING,
    (OrderStatus.DISPATCHING, OrderEvent.DELIVERY_FAILED): OrderStatus.DELIVERY_FAILED,
    # S6 已送达
    (OrderStatus.DELIVERED, OrderEvent.CONFIRM_RECEIPT): OrderStatus.COMPLETED,
    (OrderStatus.DELIVERED, OrderEvent.AUTO_COMPLETE): OrderStatus.COMPLETED,
    # S9 退款中
    (OrderStatus.REFUNDING, OrderEvent.REFUND_ARRIVED): OrderStatus.REFUNDED,
}

#: 其余 158 个非法格
ILLEGAL: list[tuple[OrderStatus, OrderEvent]] = [
    (status, event)
    for status in OrderStatus
    for event in OrderEvent
    if (status, event) not in LEGAL
]

#: 15 个状态对（去重后的箭头）
STATE_PAIRS: set[tuple[OrderStatus, OrderStatus]] = {
    (OrderStatus.PENDING_PAYMENT, OrderStatus.PAID_WAITING_ACCEPT),
    (OrderStatus.PENDING_PAYMENT, OrderStatus.CANCELLED),
    (OrderStatus.PAID_WAITING_ACCEPT, OrderStatus.ACCEPTED_COOKING),
    (OrderStatus.PAID_WAITING_ACCEPT, OrderStatus.CANCELLED),
    (OrderStatus.PAID_WAITING_ACCEPT, OrderStatus.PAID_WAITING_ACCEPT),
    (OrderStatus.ACCEPTED_COOKING, OrderStatus.READY_TO_DISPATCH),
    (OrderStatus.ACCEPTED_COOKING, OrderStatus.REFUNDING),
    (OrderStatus.READY_TO_DISPATCH, OrderStatus.DISPATCHING),
    (OrderStatus.READY_TO_DISPATCH, OrderStatus.REFUNDING),
    (OrderStatus.READY_TO_DISPATCH, OrderStatus.READY_TO_DISPATCH),
    (OrderStatus.DISPATCHING, OrderStatus.DELIVERED),
    (OrderStatus.DISPATCHING, OrderStatus.REFUNDING),
    (OrderStatus.DISPATCHING, OrderStatus.DELIVERY_FAILED),
    (OrderStatus.DELIVERED, OrderStatus.COMPLETED),
    (OrderStatus.REFUNDING, OrderStatus.REFUNDED),
}


def _order(status: OrderStatus, **overrides: object) -> Order:
    """构造一张指定状态的订单（不落库，只测状态机用）。"""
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


@pytest.fixture()
def machine() -> OrderStateMachine:
    """被测状态机（默认转换表）。"""
    return OrderStateMachine()


# ---------------------------------------------------------------------------
# 矩阵规模与转换表自洽
# ---------------------------------------------------------------------------


def test_matrix_has_176_cells() -> None:
    """11 状态 × 16 事件 = 176 格。"""
    assert len(OrderStatus) == 11
    assert len(OrderEvent) == 16
    assert len(OrderStatus) * len(OrderEvent) == 176


def test_legal_cells_are_18_and_table_matches(machine: OrderStateMachine) -> None:
    """实现表的 18 行必须与手写期望表逐格一致（含目标状态）。"""
    assert len(LEGAL) == 18
    assert len(machine.transitions()) == 18
    assert len(ILLEGAL) == 158
    for transition in machine.transitions():
        key = (transition.source, transition.event)
        assert key in LEGAL, f"实现多出非法转换：{transition.event} @ {transition.source}"
        assert transition.target is LEGAL[key]


def test_transitions_have_req_ref(machine: OrderStateMachine) -> None:
    """每条转换都要能追溯到需求号，报告里可直接引用。"""
    assert all(t.req_ref.startswith("REQ-") for t in machine.transitions())


def test_initial_status_is_pending_payment() -> None:
    """状态图 ``[*] --> S1``，待支付由订单工厂直接置位。"""
    assert INITIAL_STATUS is OrderStatus.PENDING_PAYMENT


# ---------------------------------------------------------------------------
# 合法格：resolve 与 apply
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("source", "event", "target"),
    [(source, event, target) for (source, event), target in LEGAL.items()],
    ids=[f"{event.name}@{source.name}" for source, event in LEGAL],
)
def test_legal_cell_resolves(
    machine: OrderStateMachine,
    source: OrderStatus,
    event: OrderEvent,
    target: OrderStatus,
) -> None:
    """合法格：can=True、resolve 返回正确的源/目标与副作用。"""
    assert machine.can(source, event) is True
    transition = machine.resolve(source, event)
    assert transition.source is source
    assert transition.target is target
    assert transition.effects, "每条合法转换都应声明副作用（时间戳或服务层动作）"


@pytest.mark.parametrize(
    ("source", "event", "target"),
    [(source, event, target) for (source, event), target in LEGAL.items()],
    ids=[f"{event.name}@{source.name}" for source, event in LEGAL],
)
def test_apply_legal_cell_moves_to_target(
    machine: OrderStateMachine,
    source: OrderStatus,
    event: OrderEvent,
    target: OrderStatus,
) -> None:
    """apply 后订单状态必须等于期望目标（自环则保持原状态）。"""
    order = _order(source)
    transition = machine.apply(order, event, NOW)
    assert transition.target is target
    assert order.status is target


# ---------------------------------------------------------------------------
# 非法格：必须抛 InvalidTransitionError 且订单不被修改
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("source", "event"),
    ILLEGAL,
    ids=[f"{event.name}@{source.name}" for source, event in ILLEGAL],
)
def test_illegal_cell_is_rejected(
    machine: OrderStateMachine,
    source: OrderStatus,
    event: OrderEvent,
) -> None:
    """非法格：can=False；resolve/apply 抛 InvalidTransitionError，状态不变。"""
    assert machine.can(source, event) is False
    with pytest.raises(InvalidTransitionError) as excinfo:
        machine.resolve(source, event)
    assert excinfo.value.source is source
    assert excinfo.value.event is event

    order = _order(source)
    with pytest.raises(InvalidTransitionError):
        machine.apply(order, event, NOW)
    assert order.status is source, "非法事件不得产生任何状态副作用"


# ---------------------------------------------------------------------------
# 结构与查询辅助
# ---------------------------------------------------------------------------


def test_state_pairs_are_15(machine: OrderStateMachine) -> None:
    """15 条状态对（含两条自环），与实验二状态图箭头数一致。"""
    assert set(machine.state_pairs()) == STATE_PAIRS
    assert len(machine.state_pairs()) == 15


def test_two_self_loops(machine: OrderStateMachine) -> None:
    """只有改价（S2→S2）与超时提醒（S4→S4）两条自环。"""
    self_loops = [pair for pair in machine.state_pairs() if pair[0] is pair[1]]
    assert self_loops == [
        (OrderStatus.PAID_WAITING_ACCEPT, OrderStatus.PAID_WAITING_ACCEPT),
        (OrderStatus.READY_TO_DISPATCH, OrderStatus.READY_TO_DISPATCH),
    ]


@pytest.mark.parametrize("status", list(OrderStatus), ids=[s.name for s in OrderStatus])
def test_allowed_events_match_expected(
    machine: OrderStateMachine, status: OrderStatus
) -> None:
    """每个状态的合法事件集合与期望表一致（UI 按钮可用性直接依赖它）。"""
    expected = {event for (source, event) in LEGAL if source is status}
    assert set(machine.allowed_events(status)) == expected


def test_describe_renders_table(machine: OrderStateMachine) -> None:
    """``describe()`` 给报告/``--help`` 用：表头 + 18 行。"""
    lines = machine.describe()
    assert len(lines) == 19
    assert "事件" in lines[0] and "目标状态" in lines[0]


# ---------------------------------------------------------------------------
# 副作用（时间戳）与守卫
# ---------------------------------------------------------------------------


def test_pay_stamps_paid_at(machine: OrderStateMachine) -> None:
    order = _order(OrderStatus.PENDING_PAYMENT)
    machine.apply(order, OrderEvent.PAY, NOW)
    assert order.paid_at == NOW


def test_accept_stamps_accepted_at_and_locks_price(machine: OrderStateMachine) -> None:
    """接单时间即价格锁死时刻（REQ-015）。"""
    order = _order(OrderStatus.PAID_WAITING_ACCEPT)
    machine.apply(order, OrderEvent.ACCEPT, NOW)
    assert order.accepted_at == NOW
    assert order.can_change_price() is False


def test_mark_manufactured_stamps_both_anchors(machine: OrderStateMachine) -> None:
    """标记制作完成同时写 ``manufactured_at``（回补分界）与 ``dispatch_ready_at``。"""
    order = _order(OrderStatus.ACCEPTED_COOKING)
    machine.apply(order, OrderEvent.MARK_MANUFACTURED, NOW)
    assert order.manufactured_at == NOW
    assert order.dispatch_ready_at == NOW
    assert order.is_manufactured() is True


def test_cancel_stamps_cancelled_at_and_reason(machine: OrderStateMachine) -> None:
    order = _order(OrderStatus.PENDING_PAYMENT)
    machine.apply(order, OrderEvent.CANCEL_BY_CUSTOMER, NOW, reason="顾客不想吃了")
    assert order.cancelled_at == NOW
    assert order.cancel_reason == "顾客不想吃了"


def test_price_change_self_loop_keeps_status(machine: OrderStateMachine) -> None:
    """改价自环：状态不变，也不应写支付/接单时间戳（金额由服务层更新）。"""
    order = _order(OrderStatus.PAID_WAITING_ACCEPT)
    machine.apply(order, OrderEvent.PRICE_CHANGE_CONFIRMED, NOW)
    assert order.status is OrderStatus.PAID_WAITING_ACCEPT
    assert order.paid_at is None and order.accepted_at is None


def test_timeout_reminder_self_loop_keeps_status(machine: OrderStateMachine) -> None:
    """超时提醒自环：只发提醒，不改状态、不写提醒时间（由仓储防重复）。"""
    order = _order(OrderStatus.READY_TO_DISPATCH)
    machine.apply(order, OrderEvent.TIMEOUT_NO_COURIER, NOW)
    assert order.status is OrderStatus.READY_TO_DISPATCH
    assert order.dispatch_timeout_notified_at is None


def test_pay_guard_rejects_zero_payable(machine: OrderStateMachine) -> None:
    """应付金额为 0 不允许支付（守卫 payable_positive）。"""
    order = _order(
        OrderStatus.PENDING_PAYMENT,
        goods_total_cents=0,
        delivery_fee_cents=0,
        packing_fee_cents=0,
        payable_cents=0,
    )
    with pytest.raises(BusinessRuleError, match="应付金额"):
        machine.apply(order, OrderEvent.PAY, NOW)
    assert order.status is OrderStatus.PENDING_PAYMENT


def test_manufacture_guard_rejects_duplicate(machine: OrderStateMachine) -> None:
    """重复标记制作完成被守卫拒绝（幂等保护，避免两次触发回补分界）。"""
    order = _order(OrderStatus.ACCEPTED_COOKING, manufactured_at=NOW)
    with pytest.raises(BusinessRuleError, match="已标记过"):
        machine.apply(order, OrderEvent.MARK_MANUFACTURED, NOW)
    assert order.status is OrderStatus.ACCEPTED_COOKING


def test_transitions_are_unique_by_source_and_event() -> None:
    """(源状态, 事件) 必须唯一，否则索引会静默覆盖。"""
    keys = [(t.source, t.event) for t in TRANSITIONS]
    assert len(keys) == len(set(keys))
