"""订单流转服务（M4）：订单状态的**唯一**写入口，实现 :class:`IOrderFlow`。

组件图约定「状态只经 IOrderFlow 迁移」，因此本模块做了三件事：

1. **权限与归属校验**：事件 → 权限码查表；顾客事件校验订单归属，商家事件校验店铺归属，
   配送员事件校验订单上的骑手就是当前登录人；系统事件（超时类）只允许 ``actor=None`` 调用。
2. **调用状态机**：所有合法性判断、时间戳写入都在 :class:`~waimai.domain.state_machine.OrderStateMachine`，
   本服务不允许直接给 ``order.status`` 赋值。
3. **执行副作用**：按 :class:`~waimai.domain.state_machine.OrderEffect` 在同一事务内回补库存、
   生成退款记录、调用支付网关退款、标记超时提醒、更新改价金额，并写一条操作日志。

事务边界：每次 ``transition`` 都是一个事务，状态、库存、退款记录、日志要么全成功要么全回滚，
避免出现「钱退了但库存没回补」这类脏数据。
"""

from __future__ import annotations

from datetime import datetime

from waimai.data.database import Database
from waimai.data.repositories import (
    DeliveryRepository,
    LogRepository,
    OrderRepository,
    PriceChangeRepository,
    RefundRepository,
    StockRepository,
)
from waimai.domain.entities import OperationLog, Order, RefundRecord, Session
from waimai.domain.enums import OrderEvent, OrderStatus, Permission, RefundType, Role
from waimai.domain.errors import BusinessRuleError, PermissionDeniedError
from waimai.domain.rules import has_permission, require_same_customer, require_shop_owner
from waimai.domain.state_machine import OrderEffect, OrderStateMachine, Transition
from waimai.infra.clock import Clock
from waimai.infra.ids import new_log_id, new_refund_id
from waimai.ports import IOrderFlow, IPay

#: 事件 → 所需权限码；``None`` 表示系统事件（只允许调度器以 ``actor=None`` 触发）。
EVENT_PERMISSIONS: dict[OrderEvent, Permission | None] = {
    OrderEvent.PAY: Permission.ORDER_CREATE,
    OrderEvent.TIMEOUT_UNPAID: None,
    OrderEvent.CANCEL_BY_CUSTOMER: Permission.ORDER_CANCEL,
    OrderEvent.CANCEL_BEFORE_ACCEPT: Permission.ORDER_CANCEL,
    OrderEvent.REJECT: Permission.ORDER_REJECT,
    OrderEvent.ACCEPT: Permission.ORDER_ACCEPT,
    OrderEvent.PRICE_CHANGE_CONFIRMED: Permission.PRICE_CHANGE_CONFIRM,
    OrderEvent.MARK_MANUFACTURED: Permission.ORDER_MANUFACTURE,
    OrderEvent.REFUND_APPROVED: Permission.REFUND_APPROVE,
    OrderEvent.START_DELIVERY: Permission.DELIVERY_PICKUP,
    OrderEvent.TIMEOUT_NO_COURIER: None,
    OrderEvent.DELIVERED: Permission.DELIVERY_DELIVER,
    OrderEvent.DELIVERY_FAILED: Permission.DELIVERY_FAIL,
    OrderEvent.CONFIRM_RECEIPT: Permission.ORDER_CONFIRM,
    OrderEvent.AUTO_COMPLETE: None,
    OrderEvent.REFUND_ARRIVED: Permission.REFUND_APPROVE,
}

#: 需要校验「订单属于当前顾客」的事件。
CUSTOMER_EVENTS = frozenset(
    {
        OrderEvent.PAY,
        OrderEvent.CANCEL_BY_CUSTOMER,
        OrderEvent.CANCEL_BEFORE_ACCEPT,
        OrderEvent.PRICE_CHANGE_CONFIRMED,
        OrderEvent.CONFIRM_RECEIPT,
    }
)

#: 需要校验「店铺属于当前商家」的事件。
MERCHANT_EVENTS = frozenset(
    {
        OrderEvent.ACCEPT,
        OrderEvent.REJECT,
        OrderEvent.MARK_MANUFACTURED,
        OrderEvent.REFUND_APPROVED,
    }
)

#: 需要校验「骑手即当前配送员」的事件。
COURIER_EVENTS = frozenset(
    {OrderEvent.START_DELIVERY, OrderEvent.DELIVERED, OrderEvent.DELIVERY_FAILED}
)


class OrderFlowService(IOrderFlow):
    """订单状态机服务：校验 → 迁移 → 副作用 → 审计日志。"""

    def __init__(  # pylint: disable=too-many-arguments
        self,
        db: Database,
        orders: OrderRepository,
        stocks: StockRepository,
        refunds: RefundRepository,
        deliveries: DeliveryRepository,
        price_changes: PriceChangeRepository,
        logs: LogRepository,
        pay: IPay,
        clock: Clock,
        machine: OrderStateMachine | None = None,
    ) -> None:
        self._db = db
        self._orders = orders
        self._stocks = stocks
        self._refunds = refunds
        self._deliveries = deliveries
        self._price_changes = price_changes
        self._logs = logs
        self._pay = pay
        self._clock = clock
        self._machine = machine or OrderStateMachine()

    # ---- IOrderFlow ----

    def transition(
        self,
        order_id: str,
        event: OrderEvent,
        actor: Session | None = None,
        note: str = "",
    ) -> Order:
        """执行一次状态迁移并返回迁移后的订单（非法转换会抛 :class:`InvalidTransitionError`）。"""
        with self._db.transaction():
            order = self._orders.must_get(order_id)
            self._authorize(order, event, actor)
            before = order.status
            moment = self._clock.now()
            transition = self._machine.apply(order, event, moment, note)
            self._apply_effects(order, transition, actor, note, moment)
            self._orders.save(order)
            self._write_log(order, event, before, actor, note, moment)
        return self._orders.must_get(order_id)

    def can(self, order_id: str, event: OrderEvent, actor: Session) -> bool:
        """订单当前状态下该事件是否被接受（含权限判定，不写库）。"""
        order = self._orders.must_get(order_id)
        if not self._machine.can(order.status, event):
            return False
        try:
            self._authorize(order, event, actor)
        except (PermissionDeniedError, BusinessRuleError):
            return False
        return True

    def get(self, order_id: str, actor: Session) -> Order:
        """按数据范围读取订单详情；越权抛 :class:`PermissionDeniedError`。"""
        order = self._orders.must_get(order_id)
        if actor.role is Role.ADMIN:
            return order
        if actor.role is Role.CUSTOMER and order.customer_id == actor.user_id:
            return order
        if actor.role is Role.MERCHANT and order.shop_id == actor.shop_id:
            return order
        if actor.role is Role.COURIER and order.courier_id == actor.user_id:
            return order
        raise PermissionDeniedError("无权查看该订单")

    # ---- 查询辅助 ----

    def allowed_events(self, order: Order, actor: Session | None) -> list[OrderEvent]:
        """当前状态下、当前身份可以执行的事件（UI 按钮显隐依据）。"""
        events: list[OrderEvent] = []
        for event in self._machine.allowed_events(order.status):
            try:
                self._authorize(order, event, actor)
            except (PermissionDeniedError, BusinessRuleError):
                continue
            events.append(event)
        return events

    # ---- 权限 ----

    def _authorize(
        self, order: Order, event: OrderEvent, actor: Session | None
    ) -> None:
        permission = EVENT_PERMISSIONS.get(event, Permission.ORDER_VIEW_OWN)
        if permission is None:
            if actor is not None:
                raise PermissionDeniedError(f"「{event.value}」是系统事件，不能由用户手动触发")
            return
        if actor is None:
            raise PermissionDeniedError("该事件必须由登录用户发起")
        if permission is not None and not has_permission(actor.role, permission):
            raise PermissionDeniedError(f"当前角色无权执行「{event.value}」")
        if event in CUSTOMER_EVENTS:
            require_same_customer(order, actor)
        elif event in MERCHANT_EVENTS:
            require_shop_owner(order, actor.shop_id, actor)
        elif event in COURIER_EVENTS:
            if order.courier_id != actor.user_id:
                raise PermissionDeniedError("只能操作分配给自己的配送订单")

    # ---- 副作用 ----

    def _apply_effects(
        self,
        order: Order,
        transition: Transition,
        actor: Session | None,
        note: str,
        moment: datetime,
    ) -> None:
        restore = order.should_restock_on_refund()
        for effect in transition.effects:
            if effect is OrderEffect.RESTOCK:
                self._restock(order, moment)
            elif effect is OrderEffect.CREATE_REFUND_RECORD:
                self._create_refund_record(order, actor, note, restore)
            elif effect is OrderEffect.FULL_REFUND:
                self._pay.refund(order, order.payable_cents, note or transition.note)
            elif effect is OrderEffect.UPDATE_PAYABLE:
                self._apply_price_change(order)
            elif effect is OrderEffect.REMIND_MERCHANT:
                # 同时写库与写实体，避免后续 save(order) 用旧值覆盖提醒时间戳
                self._orders.mark_dispatch_notified(order.order_id, moment)
                order.dispatch_timeout_notified_at = moment
            elif effect is OrderEffect.MARK_DISPATCH_FAILED:
                self._close_delivery(order, moment, note)
            elif effect is OrderEffect.STAMP_REFUNDED:
                self._refund_arrived(order, moment)

    def _restock(self, order: Order, moment: datetime) -> None:
        """按订单明细回补库存；库存按「下单当日」的库存行回补。"""
        on = order.created_at.date() if order.created_at else moment.date()
        for item in order.items:
            self._stocks.replenish(order.shop_id, item.dish_id, on, item.qty)

    def _create_refund_record(
        self, order: Order, actor: Session | None, note: str, restore: bool
    ) -> None:
        refund_type = (
            RefundType.CANCEL_REFUND if restore else RefundType.AFTERSALE_REFUND
        )
        record = RefundRecord(
            refund_id=new_refund_id(self._clock.now()),
            order_id=order.order_id,
            amount_cents=order.payable_cents,
            refund_type=refund_type,
            reason=note or refund_type.value,
            restock=restore,
            operator_id=actor.user_id if actor else "",
        )
        self._refunds.create(record)

    def _apply_price_change(self, order: Order) -> None:
        request = self._price_changes.pending_for(order.order_id)
        if request is None:
            raise BusinessRuleError("没有待确认的改价申请")
        order.payable_cents = request.new_payable_cents
        self._price_changes.respond(request.request_id, True, self._clock.now())

    def _close_delivery(self, order: Order, moment: datetime, reason: str) -> None:
        record = self._deliveries.by_order(order.order_id)
        if record is not None:
            record.mark_failed(moment, reason)
            self._deliveries.update(record, record.status)

    def _refund_arrived(self, order: Order, moment: datetime) -> None:
        pending = [item for item in self._refunds.by_order(order.order_id) if not item.refunded]
        for record in pending:
            self._refunds.mark_refunded(record.refund_id, moment)

    # ---- 日志 ----

    def _write_log(
        self,
        order: Order,
        event: OrderEvent,
        before: OrderStatus,
        actor: Session | None,
        note: str,
        moment: datetime,
    ) -> None:
        log = OperationLog(
            log_id=new_log_id(moment),
            actor_id=actor.user_id if actor else "",
            actor_role=actor.role if actor else Role.ADMIN,
            action=event.value,
            target_type="order",
            target_id=order.order_id,
            before_state=before.value,
            after_state=order.status.value,
            detail=note or "—",
            created_at=moment,
        )
        self._logs.append(log, order_id=order.order_id, shop_id=order.shop_id)
