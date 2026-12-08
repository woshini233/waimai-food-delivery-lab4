"""配送调度服务（M6）：抢单池、抢单/指派、取餐送达与配送失败上报（REQ-012/019/020）。

设计要点：

* **状态唯一入口**：``START_DELIVERY`` / ``DELIVERED`` / ``DELIVERY_FAILED`` 三个事件
  一律委托 :class:`~waimai.services.flow_service.OrderFlowService.transition`，
  本服务只做身份、在线状态、在途上限、配送记录等前置校验与落库。
* **骑手归属先落库**：状态机的 ``ASSIGN_COURIER`` 副作用目前只由仓储写入
  （``orders.courier_id``），因此抢单/指派必须先 ``orders.save`` 再触发
  ``START_DELIVERY``，否则状态机的「只能操作分配给自己的订单」校验会失败。
* **配送记录与订单状态同事务**：配送记录的时间点（抢单/送达/失败）与订单状态
  在同一个 ``BEGIN IMMEDIATE`` 事务内提交，避免出现「订单已送达但记录未更新」。
"""

from __future__ import annotations

import sqlite3
from datetime import datetime

from ..data import mappers
from ..data.database import Database
from ..data.repositories import (
    DeliveryRepository,
    LogRepository,
    OrderRepository,
    UserRepository,
)
from ..domain.entities import Courier, DeliveryRecord, Order, Session
from ..domain.enums import OrderEvent, OrderStatus, Permission
from ..domain.errors import (
    BusinessRuleError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from ..domain.rules import (
    COURIER_MAX_ACTIVE_ORDERS,
    has_permission,
    require_permission,
    require_shop_owner,
)
from ..infra.clock import Clock
from ..infra.ids import new_delivery_id
from .flow_service import OrderFlowService


class DispatchService:
    """抢单池与配送履约（M6，对应 UML 组件图中的 ``IDispatch``）。"""

    def __init__(  # pylint: disable=too-many-arguments
        self,
        db: Database,
        orders: OrderRepository,
        deliveries: DeliveryRepository,
        logs: LogRepository,
        flow: OrderFlowService,
        clock: Clock,
    ) -> None:
        del logs  # 状态迁移日志由 OrderFlowService 统一写入，这里不重复记录
        self._db = db
        self._orders = orders
        self._deliveries = deliveries
        self._flow = flow
        self._clock = clock
        self._users = UserRepository(db)

    # ---- 查询 ----

    def pool(self, session: Session) -> list[Order]:
        """抢单池：待配送且尚未分配骑手的订单（配送员与商家均可查看）。"""
        if not (
            has_permission(session.role, Permission.DELIVERY_GRAB)
            or has_permission(session.role, Permission.ORDER_VIEW_SHOP)
        ):
            raise PermissionDeniedError("当前角色无权查看抢单池")
        return self._orders.list_ready_dispatch()

    def my_active(self, session: Session) -> list[Order]:
        """当前配送员的在途订单（非终态）。"""
        require_permission(session, Permission.DELIVERY_GRAB)
        return self._orders.list_active_for_courier(session.user_id)

    def history(self, session: Session) -> list[Order]:
        """当前配送员的历史配送订单（按抢单时间倒序）。"""
        require_permission(session, Permission.DELIVERY_GRAB)
        orders: list[Order] = []
        for record in self._deliveries.list_by_courier(session.user_id):
            order = self._orders.by_id(record.order_id)
            if order is not None:
                orders.append(order)
        return orders

    # ---- 抢单 / 指派 ----

    def grab(self, session: Session, order_id: str) -> Order:
        """配送员抢单：先落骑手归属与配送记录，再触发「取餐出发」（S4→S5）。"""
        require_permission(session, Permission.DELIVERY_GRAB)
        self._load_available_courier(session)
        order = self._orders.must_get(order_id)
        self._ensure_grabbable(order)
        moment = self._clock.now()
        with self._db.transaction():
            self._bind_courier(order.order_id, session.user_id, moment)
            record = DeliveryRecord(
                delivery_id=new_delivery_id(moment),
                order_id=order.order_id,
                courier_id=session.user_id,
                assign_type="抢单",
                status="配送中",
                grabbed_at=moment,
                picked_up_at=moment,
            )
            try:
                record.delivery_id = self._deliveries.create(record, "配送中")
            except sqlite3.IntegrityError as exc:
                raise BusinessRuleError("该订单已被其他配送员接走，请刷新后重试") from exc
            self._flow.transition(
                order_id,
                OrderEvent.START_DELIVERY,
                session,
                note="配送员抢单成功，已取餐出发",
            )
        return self._orders.must_get(order_id)

    def assign(self, session: Session, order_id: str, courier_id: str) -> Order:
        """商家把待配送订单指派给指定配送员（同样以「取餐出发」事件进入配送中）。"""
        require_permission(session, Permission.ORDER_VIEW_SHOP)
        order = self._orders.must_get(order_id)
        require_shop_owner(order, session.shop_id, session)
        self._ensure_grabbable(order)
        courier = self._load_courier(courier_id)
        courier_session = mappers.session_from_user(courier)
        self._ensure_available(courier)
        moment = self._clock.now()
        with self._db.transaction():
            self._bind_courier(order.order_id, courier_id, moment)
            record = DeliveryRecord(
                delivery_id=new_delivery_id(moment),
                order_id=order.order_id,
                courier_id=courier_id,
                assign_type="派单",
                status="配送中",
                grabbed_at=moment,
                picked_up_at=moment,
            )
            try:
                record.delivery_id = self._deliveries.create(record, "配送中")
            except sqlite3.IntegrityError as exc:
                raise BusinessRuleError("该订单已被其他配送员接走，请刷新后重试") from exc
            self._flow.transition(
                order_id,
                OrderEvent.START_DELIVERY,
                courier_session,
                note=f"商家「{session.name}」指派配送员「{courier.name}」",
            )
        return self._orders.must_get(order_id)

    # ---- 送达 / 失败 ----

    def deliver(self, session: Session, order_id: str) -> Order:
        """配送员确认送达（S5→S6），同时更新配送记录的送达时间。"""
        require_permission(session, Permission.DELIVERY_DELIVER)
        order = self._flow.get(order_id, session)
        moment = self._clock.now()
        with self._db.transaction():
            self._flow.transition(
                order_id, OrderEvent.DELIVERED, session, note="配送员确认已送达"
            )
            record = self._deliveries.by_order(order.order_id)
            if record is not None:
                record.mark_delivered(moment)
                self._deliveries.update(record, "已送达")
        return self._orders.must_get(order_id)

    def report_failure(self, session: Session, order_id: str, reason: str) -> Order:
        """配送员上报配送失败（S5→S11），记录失败原因供平台纠纷裁决。"""
        require_permission(session, Permission.DELIVERY_FAIL)
        text = reason.strip()
        if not text:
            raise ValidationError("请填写配送失败原因")
        order = self._flow.get(order_id, session)
        moment = self._clock.now()
        with self._db.transaction():
            self._flow.transition(
                order_id, OrderEvent.DELIVERY_FAILED, session, note=text
            )
            record = self._deliveries.by_order(order.order_id)
            if record is not None:
                record.mark_failed(moment, text)
                record.status = "配送失败"
                self._deliveries.update(record, "配送失败")
        return self._orders.must_get(order_id)

    # ---- 内部校验 ----

    def _load_courier(self, courier_id: str) -> Courier:
        """按用户 ID 读取配送员，角色不符视为不存在。"""
        user = self._users.by_id(courier_id)
        if user is None or not isinstance(user, Courier):
            raise NotFoundError(f"配送员不存在：{courier_id}")
        return user

    def _load_available_courier(self, session: Session) -> Courier:
        """校验当前登录配送员可接单：账号类型、在线状态、在途上限。"""
        courier = self._load_courier(session.user_id)
        self._ensure_available(courier)
        return courier

    def _ensure_available(self, courier: Courier) -> None:
        """配送员必须在线且未达到在途订单上限（REQ-012）。"""
        if not courier.online:
            raise BusinessRuleError("请先在配送员工作台切换为在线状态")
        active = self._users.count_active_orders(mappers.to_pk(courier.user_id))
        if active >= COURIER_MAX_ACTIVE_ORDERS:
            raise BusinessRuleError(
                f"在途订单已达上限 {COURIER_MAX_ACTIVE_ORDERS} 单，请先完成配送"
            )

    def _ensure_grabbable(self, order: Order) -> None:
        """订单必须处于「待配送」且尚无骑手，才可抢单或指派。"""
        if order.status is not OrderStatus.READY_TO_DISPATCH:
            raise BusinessRuleError(f"订单当前为「{order.status.value}」，不能接单")
        if order.courier_id:
            raise BusinessRuleError("该订单已被其他配送员接走")

    def _bind_courier(self, order_id: str, courier_id: str, moment: datetime) -> None:
        """原子地把骑手归属写入订单（状态机的 ASSIGN_COURIER 副作用由此承担）。

        缺陷 D8：原先「事务外检查 + 事务内无条件覆盖」在并发抢/派同一单时会让
        第二个请求覆盖 courier_id 或撞 ``delivery_records.order_id`` 唯一约束。
        改为条件 UPDATE（``courier_id IS NULL AND status='待配送'``），只有真正
        抢到的那一个请求能继续，输家得到普通业务异常而不是 sqlite3 异常。
        """
        if not self._orders.claim_courier(
            order_id, courier_id, OrderStatus.READY_TO_DISPATCH, moment
        ):
            raise BusinessRuleError("该订单已被其他配送员接走，请刷新后重试")
