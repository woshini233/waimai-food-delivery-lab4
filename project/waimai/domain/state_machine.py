"""订单状态机：表驱动实现实验二状态图的 15 条状态间转换 + 1 条初始进入。

设计要点：

* **单一迁移入口**：订单状态只能经过本模块的 :meth:`OrderStateMachine.apply` 修改，
  服务层不得直接给 ``order.status`` 赋值（组件图约定「状态只经 IOrderFlow 迁移」）。
* **表驱动**：所有合法转换收在 :data:`TRANSITIONS` 里，测试可对 11 状态 × 18 事件
  的全矩阵断言「该通的通、该拒的拒」，新增状态不用改 ``if/elif`` 长链。
* **guard 是纯函数**：只看传入的订单对象，不查数据库；需要的事实由服务层预取。
* **副作用以 Effect 声明**：状态机只负责改状态与时间戳，扣库存/退款/日志等由服务层
  根据返回的 :class:`Transition` 在同一事务内执行。
* 初始进入 ``[*]→待支付`` 不占转换表：由 ``OrderFactory``（服务层）创建时直接置位。

口径说明：状态图标注「16 条合法转换」= 15 条状态间转换 + 1 条初始进入；
其中 ``S2→S2`` 改价自环、``S4→S4`` 超时提醒自环也在 15 条之内。本表按「事件」展开，
共 18 行（``S1→S8`` 与 ``S2→S8`` 各有两个不同事件，``S3/S4/S5→S9`` 共用「退款经同意」），
状态对仍为 15 对。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from enum import Enum

from waimai.domain.entities import Order
from waimai.domain.enums import OrderEvent, OrderStatus
from waimai.domain.errors import BusinessRuleError, InvalidTransitionError

#: 转换的初始状态（状态图 ``[*] --> S1``），由订单工厂直接落库，不经过状态机。
INITIAL_STATUS = OrderStatus.PENDING_PAYMENT


class OrderEffect(str, Enum):
    """状态转换需要服务层执行的副作用（在同一事务内完成）。"""

    STAMP_PAID = "记录支付时间"
    STAMP_ACCEPTED = "记录接单时间并锁价"
    SET_MANUFACTURED = "记录制作完成时间（同时翻转库存回补分界）"
    REGISTER_DISPATCH_DEADLINE = "登记待配送时刻，供 15 分钟超时扫描"
    ASSIGN_COURIER = "记录配送员并开始配送"
    STAMP_DELIVERED = "记录送达时间，启动 24 小时自动完成计时"
    STAMP_COMPLETED = "记录完成时间"
    STAMP_CANCELLED = "记录取消时间与原因"
    STAMP_REFUNDED = "记录退款到账时间"
    CREATE_REFUND_RECORD = "生成退款记录"
    RESTOCK = "回补库存（未标记制作完成）"
    FULL_REFUND = "全额退款"
    REMIND_MERCHANT = "超时未接单提醒（自环，不改状态）"
    UPDATE_PAYABLE = "按改价结果更新应付金额（自环）"
    MARK_DISPATCH_FAILED = "记录配送失败"


@dataclass(frozen=True)
class Transition:
    """一条合法转换：事件 + 源状态 → 目标状态 + 副作用 + 守卫 + 说明。"""

    event: OrderEvent
    source: OrderStatus
    target: OrderStatus
    effects: tuple[OrderEffect, ...] = ()
    guard: str = ""
    note: str = ""
    req_ref: str = ""


def _guard_payable_positive(order: Order) -> None:
    """支付前订单应付金额必须大于 0。"""
    if order.compute_payable() <= 0:
        raise BusinessRuleError("订单应付金额必须大于 0 才能支付")


def _guard_price_change_window(order: Order) -> None:
    """改价只允许在「已支付待接单」窗口（REQ-015）。"""
    if not order.can_change_price():
        raise BusinessRuleError("当前状态不允许改价（仅已支付待接单可改价）")


def _guard_refund_allowed(order: Order) -> None:
    """只有在可退款状态才允许转退款中（状态图 S3/S4/S5→S9）。"""
    if not order.can_request_refund():
        raise BusinessRuleError("当前状态不允许申请退款")


def _guard_manufacture_not_done(order: Order) -> None:
    """标记制作完成前必须尚未标记过（幂等保护）。"""
    if order.is_manufactured():
        raise BusinessRuleError("该订单已标记过制作完成，请勿重复操作")


#: guard 名称 → 纯函数。空字符串代表无守卫。
GUARDS: dict[str, Callable[[Order], None]] = {
    "": lambda order: None,
    "payable_positive": _guard_payable_positive,
    "price_change_window": _guard_price_change_window,
    "refund_allowed": _guard_refund_allowed,
    "manufacture_not_done": _guard_manufacture_not_done,
}


#: 状态图全部合法转换（18 个事件标签 / 15 个状态对）。
TRANSITIONS: tuple[Transition, ...] = (
    # ---- 待支付 S1 ----
    Transition(
        OrderEvent.PAY,
        OrderStatus.PENDING_PAYMENT,
        OrderStatus.PAID_WAITING_ACCEPT,
        effects=(OrderEffect.STAMP_PAID,),
        guard="payable_positive",
        note="支付成功（模拟支付网关）",
        req_ref="REQ-010",
    ),
    Transition(
        OrderEvent.TIMEOUT_UNPAID,
        OrderStatus.PENDING_PAYMENT,
        OrderStatus.CANCELLED,
        effects=(OrderEffect.STAMP_CANCELLED, OrderEffect.RESTOCK),
        note="超时未支付自动取消并回补库存",
        req_ref="REQ-009",
    ),
    Transition(
        OrderEvent.CANCEL_BY_CUSTOMER,
        OrderStatus.PENDING_PAYMENT,
        OrderStatus.CANCELLED,
        effects=(OrderEffect.STAMP_CANCELLED, OrderEffect.RESTOCK),
        note="顾客主动取消待支付订单并回补库存",
        req_ref="REQ-016",
    ),
    # ---- 已支付待接单 S2 ----
    Transition(
        OrderEvent.ACCEPT,
        OrderStatus.PAID_WAITING_ACCEPT,
        OrderStatus.ACCEPTED_COOKING,
        effects=(OrderEffect.STAMP_ACCEPTED,),
        note="商家接单，此刻价格锁死",
        req_ref="REQ-011/015",
    ),
    Transition(
        OrderEvent.CANCEL_BEFORE_ACCEPT,
        OrderStatus.PAID_WAITING_ACCEPT,
        OrderStatus.CANCELLED,
        effects=(
            OrderEffect.STAMP_CANCELLED,
            OrderEffect.FULL_REFUND,
            OrderEffect.CREATE_REFUND_RECORD,
            OrderEffect.RESTOCK,
        ),
        note="接单前取消：全额退款 + 回补（未制作）",
        req_ref="REQ-016/017",
    ),
    Transition(
        OrderEvent.REJECT,
        OrderStatus.PAID_WAITING_ACCEPT,
        OrderStatus.CANCELLED,
        effects=(
            OrderEffect.STAMP_CANCELLED,
            OrderEffect.FULL_REFUND,
            OrderEffect.CREATE_REFUND_RECORD,
            OrderEffect.RESTOCK,
        ),
        note="商家拒单：全额退款 + 回补（未制作）",
        req_ref="REQ-016/017",
    ),
    Transition(
        OrderEvent.PRICE_CHANGE_CONFIRMED,
        OrderStatus.PAID_WAITING_ACCEPT,
        OrderStatus.PAID_WAITING_ACCEPT,
        effects=(OrderEffect.UPDATE_PAYABLE,),
        guard="price_change_window",
        note="改价自环：顾客确认后更新应付，涨价补差/降价退回",
        req_ref="REQ-015",
    ),
    # ---- 已接单制作中 S3 ----
    Transition(
        OrderEvent.MARK_MANUFACTURED,
        OrderStatus.ACCEPTED_COOKING,
        OrderStatus.READY_TO_DISPATCH,
        effects=(
            OrderEffect.SET_MANUFACTURED,
            OrderEffect.REGISTER_DISPATCH_DEADLINE,
        ),
        guard="manufacture_not_done",
        note="★库存回补唯一分界：此后退款不回补",
        req_ref="REQ-018",
    ),
    Transition(
        OrderEvent.REFUND_APPROVED,
        OrderStatus.ACCEPTED_COOKING,
        OrderStatus.REFUNDING,
        effects=(
            OrderEffect.CREATE_REFUND_RECORD,
            OrderEffect.FULL_REFUND,
            OrderEffect.RESTOCK,
        ),
        guard="refund_allowed",
        note="未标记制作完成 → 按取消处理：全额退款 + 回补",
        req_ref="REQ-018",
    ),
    # ---- 待配送 S4 ----
    Transition(
        OrderEvent.START_DELIVERY,
        OrderStatus.READY_TO_DISPATCH,
        OrderStatus.DISPATCHING,
        effects=(OrderEffect.ASSIGN_COURIER,),
        note="配送员接单并取餐",
        req_ref="REQ-012",
    ),
    Transition(
        OrderEvent.REFUND_APPROVED,
        OrderStatus.READY_TO_DISPATCH,
        OrderStatus.REFUNDING,
        effects=(
            OrderEffect.CREATE_REFUND_RECORD,
            OrderEffect.FULL_REFUND,
        ),
        guard="refund_allowed",
        note="已标记制作完成 → 按退款处理：全额退款、不回补",
        req_ref="REQ-018",
    ),
    Transition(
        OrderEvent.TIMEOUT_NO_COURIER,
        OrderStatus.READY_TO_DISPATCH,
        OrderStatus.READY_TO_DISPATCH,
        effects=(OrderEffect.REMIND_MERCHANT,),
        note="自环：超时 15 分钟无骑手 → 提醒商家改派/加价/转退款，不改状态",
        req_ref="REQ-013",
    ),
    # ---- 配送中 S5 ----
    Transition(
        OrderEvent.DELIVERED,
        OrderStatus.DISPATCHING,
        OrderStatus.DELIVERED,
        effects=(OrderEffect.STAMP_DELIVERED,),
        note="配送员点击送达（记录送达时间，启动 24h 自动完成）",
        req_ref="REQ-019/022",
    ),
    Transition(
        OrderEvent.REFUND_APPROVED,
        OrderStatus.DISPATCHING,
        OrderStatus.REFUNDING,
        effects=(
            OrderEffect.CREATE_REFUND_RECORD,
            OrderEffect.FULL_REFUND,
        ),
        guard="refund_allowed",
        note="配送中退款：全额退款、不回补",
        req_ref="REQ-018",
    ),
    Transition(
        OrderEvent.DELIVERY_FAILED,
        OrderStatus.DISPATCHING,
        OrderStatus.DELIVERY_FAILED,
        effects=(OrderEffect.MARK_DISPATCH_FAILED,),
        note="上报配送失败并经平台核实",
        req_ref="REQ-020",
    ),
    # ---- 已送达 S6 ----
    Transition(
        OrderEvent.CONFIRM_RECEIPT,
        OrderStatus.DELIVERED,
        OrderStatus.COMPLETED,
        effects=(OrderEffect.STAMP_COMPLETED,),
        note="顾客确认收货",
        req_ref="REQ-022",
    ),
    Transition(
        OrderEvent.AUTO_COMPLETE,
        OrderStatus.DELIVERED,
        OrderStatus.COMPLETED,
        effects=(OrderEffect.STAMP_COMPLETED,),
        note="送达满 24 小时（可配 2~72）自动完成",
        req_ref="REQ-022",
    ),
    # ---- 退款中 S9 ----
    Transition(
        OrderEvent.REFUND_ARRIVED,
        OrderStatus.REFUNDING,
        OrderStatus.REFUNDED,
        effects=(OrderEffect.STAMP_REFUNDED,),
        note="退款到账，订单终态",
        req_ref="REQ-017",
    ),
)


def _stamp(order: Order, effect: OrderEffect, now: datetime, reason: str) -> None:
    """执行「只动订单时间戳/字段」的副作用；库存/退款记录由服务层处理。"""
    if effect is OrderEffect.STAMP_PAID:
        order.paid_at = now
    elif effect is OrderEffect.STAMP_ACCEPTED:
        order.accepted_at = now  # 价格自此刻锁死（REQ-015）
    elif effect is OrderEffect.SET_MANUFACTURED:
        order.manufactured_at = now  # ★ 回补分界
    elif effect is OrderEffect.REGISTER_DISPATCH_DEADLINE:
        order.dispatch_ready_at = now
    elif effect is OrderEffect.STAMP_DELIVERED:
        order.delivered_at = now
    elif effect is OrderEffect.STAMP_COMPLETED:
        order.completed_at = now
    elif effect is OrderEffect.STAMP_CANCELLED:
        order.cancelled_at = now
        if reason:
            order.cancel_reason = reason
    elif effect is OrderEffect.STAMP_REFUNDED:
        order.refunded_at = now


class OrderStateMachine:
    """订单状态机：查表校验 + 应用转换 + 生成时间戳。"""

    def __init__(self, transitions: tuple[Transition, ...] = TRANSITIONS) -> None:
        self._transitions = transitions
        self._index: dict[tuple[OrderStatus, OrderEvent], Transition] = {
            (transition.source, transition.event): transition for transition in transitions
        }

    # ---- 查询 ----

    def resolve(self, source: OrderStatus, event: OrderEvent) -> Transition:
        """返回 (源状态, 事件) 对应的转换；非法转换抛 :class:`InvalidTransitionError`。"""
        try:
            return self._index[(source, event)]
        except KeyError as exc:
            raise InvalidTransitionError("", source, event) from exc

    def can(self, source: OrderStatus, event: OrderEvent) -> bool:
        """该状态下是否允许该事件（不做 guard 判定，guard 需要订单事实）。"""
        return (source, event) in self._index

    def allowed_events(self, source: OrderStatus) -> tuple[OrderEvent, ...]:
        """某状态下的全部合法事件（UI 据此决定按钮可用性）。"""
        return tuple(
            event for (status, event) in self._index if status is source
        )

    def transitions(self) -> tuple[Transition, ...]:
        """全部转换表（文档与测试用）。"""
        return self._transitions

    def state_pairs(self) -> tuple[tuple[OrderStatus, OrderStatus], ...]:
        """去重后的状态对（应为 15 条，用于与状态图对齐的测试）。"""
        seen: list[tuple[OrderStatus, OrderStatus]] = []
        for transition in self._transitions:
            pair = (transition.source, transition.target)
            if pair not in seen:
                seen.append(pair)
        return tuple(seen)

    # ---- 迁移 ----

    def apply(
        self,
        order: Order,
        event: OrderEvent,
        now: datetime,
        reason: str = "",
    ) -> Transition:
        """校验并应用一次转换：先 guard、再改状态、最后写时间戳；返回转换以便服务层执行副作用。"""
        transition = self.resolve(order.status, event)
        try:
            GUARDS[transition.guard](order)
        except KeyError as exc:  # pragma: no cover - 表数据错误时才可能触发
            raise InvalidTransitionError(order.order_id, order.status, event) from exc
        order.status = transition.target
        for effect in transition.effects:
            _stamp(order, effect, now, reason)
        return transition

    def describe(self) -> list[str]:
        """把转换表渲染成文本表格，供报告与 ``--help`` 使用。"""
        lines = [f"{'事件':<12}{'源状态':<14}{'目标状态':<14}{'副作用'}"]
        for transition in self._transitions:
            effects = ",".join(effect.value for effect in transition.effects)
            lines.append(
                f"{transition.event.value:<12}{transition.source.value:<14}"
                f"{transition.target.value:<14}{effects}"
            )
        return lines
