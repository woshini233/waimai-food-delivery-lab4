"""售后与纠纷服务（M7）：退款申请/审批/到账确认与纠纷上报/裁决（REQ-016~020）。

职责边界：

* **退款**：申请阶段只做「顾客本人 + 可退款状态 + 原因」校验并写审计日志；
  真正生成 ``refund_records`` 与退款扣款由 ``OrderFlowService`` 在
  ``REFUND_APPROVED`` / ``CANCEL_*`` 的副作用里完成，避免同一次退款落两条记录。
* **纠纷**：任何当事方（顾客/商家/配送员）可对可见订单发起纠纷；只有平台管理员
  可裁决，裁决结果写回纠纷记录并记 ``dispute.judge`` 审计日志。
* **数据范围**：非管理员只能看到与自己相关的订单/纠纷（顾客本人、本店、本人配送）。
"""

from __future__ import annotations

from ..data.database import Database
from ..data.repositories import (
    DisputeRepository,
    LogRepository,
    OrderRepository,
    RefundRepository,
)
from ..domain.entities import DisputeRecord, OperationLog, Order, RefundRecord, Session
from ..domain.enums import DisputeLiableParty, OrderEvent, Permission, Role
from ..domain.errors import (
    BusinessRuleError,
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)
from ..domain.rules import (
    require_permission,
    require_same_customer,
    require_shop_owner,
)
from ..infra.clock import Clock
from ..infra.ids import new_log_id
from .flow_service import OrderFlowService

#: 允许上报的纠纷类型（对应纠纷表的 CHECK 约束）。
DISPUTE_TYPES: tuple[str, ...] = ("配送失败", "地址异常", "退款纠纷")


class AfterSaleService:
    """退款与纠纷用例（M7，对应 UML 组件图中的履约售后模块）。"""

    def __init__(  # pylint: disable=too-many-arguments
        self,
        db: Database,
        orders: OrderRepository,
        refunds: RefundRepository,
        disputes: DisputeRepository,
        logs: LogRepository,
        flow: OrderFlowService,
        clock: Clock,
    ) -> None:
        self._db = db
        self._orders = orders
        self._refunds = refunds
        self._disputes = disputes
        self._logs = logs
        self._flow = flow
        self._clock = clock

    # ---- 退款 ----

    def request_refund(self, session: Session, order_id: str, reason: str) -> Order:
        """顾客申请退款：校验订单可退款并写审计日志（退款记录在审批通过时生成）。"""
        require_permission(session, Permission.REFUND_REQUEST)
        order = self._flow.get(order_id, session)
        require_same_customer(order, session)
        text = reason.strip()
        if not text:
            raise ValidationError("请填写退款原因")
        if not order.can_request_refund():
            raise BusinessRuleError(
                f"订单当前为「{order.status.value}」，不能申请退款"
            )
        policy = (
            "已标记制作完成，审批通过后不回补库存"
            if order.is_manufactured()
            else "尚未标记制作完成，审批通过后回补库存"
        )
        moment = self._clock.now()
        with self._db.transaction():
            self._logs.append(
                OperationLog(
                    log_id=new_log_id(moment),
                    actor_id=session.user_id,
                    actor_role=session.role,
                    action="申请退款",
                    target_type="order",
                    target_id=order.order_id,
                    before_state=order.status.value,
                    after_state=order.status.value,
                    detail=f"{policy}；原因：{text}",
                    created_at=moment,
                ),
                order_id=order.order_id,
                shop_id=order.shop_id,
            )
        return order

    def approve_refund(self, session: Session, order_id: str, note: str = "") -> Order:
        """商家（或平台管理员）同意退款：S3/S4/S5→S9，并按制作状态决定是否回补。"""
        require_permission(session, Permission.REFUND_APPROVE)
        order = self._flow.get(order_id, session)
        require_shop_owner(order, session.shop_id, session)
        text = note.strip() or "商家同意退款申请"
        return self._flow.transition(
            order_id, OrderEvent.REFUND_APPROVED, session, note=text
        )

    def mark_refund_arrived(self, session: Session, order_id: str) -> Order:
        """平台确认退款到账：S9→S10，并把处理中的退款记录标记为已退款。"""
        if session.role is not Role.ADMIN:
            raise PermissionDeniedError("仅平台管理员可确认退款到账")
        require_permission(session, Permission.REFUND_APPROVE)
        self._flow.get(order_id, session)
        return self._flow.transition(
            order_id, OrderEvent.REFUND_ARRIVED, session, note="平台确认退款到账"
        )

    def pending_refunds(self, session: Session) -> list[RefundRecord]:
        """处理中的退款列表：管理员看全量，商家只看本店订单。"""
        require_permission(session, Permission.REFUND_APPROVE)
        records = self._refunds.list_pending()
        if session.role is Role.ADMIN:
            return records
        return [
            record
            for record in records
            if self._shop_of(record.order_id) == session.shop_id
        ]

    # ---- 纠纷 ----

    def raise_dispute(
        self,
        session: Session,
        order_id: str,
        reason: str,
        dispute_type: str = "配送失败",
    ) -> DisputeRecord:
        """上报纠纷（当事方均可），状态为「待处理」，等待平台裁决。"""
        if dispute_type not in DISPUTE_TYPES:
            raise ValidationError(f"未知的纠纷类型：{dispute_type}")
        text = reason.strip()
        if not text:
            raise ValidationError("请填写纠纷说明")
        order = self._flow.get(order_id, session)
        moment = self._clock.now()
        with self._db.transaction():
            created = self._disputes.create(
                DisputeRecord(
                    dispute_id="",
                    order_id=order.order_id,
                    complainant_id=session.user_id,
                    reason=text,
                    dispute_type=dispute_type,
                    created_at=moment,
                    status="待处理",
                )
            )
            self._logs.append(
                OperationLog(
                    log_id=new_log_id(moment),
                    actor_id=session.user_id,
                    actor_role=session.role,
                    action="dispute.raise",
                    target_type="dispute",
                    target_id=created,
                    before_state="",
                    after_state="待处理",
                    detail=f"{dispute_type}：{text}",
                    created_at=moment,
                ),
                order_id=order.order_id,
                shop_id=order.shop_id,
            )
            dispute = self._disputes.by_id(created)
        if dispute is None:  # pragma: no cover - 刚写入的记录必然存在
            raise NotFoundError(f"纠纷记录创建失败：{created}")
        return dispute

    def list_disputes(
        self, session: Session, status: str | None = None
    ) -> list[DisputeRecord]:
        """纠纷列表：管理员看全量，其他角色只看与自己相关订单的纠纷。"""
        disputes = self._disputes.list_disputes(status)
        if session.role is Role.ADMIN:
            return disputes
        visible: list[DisputeRecord] = []
        for dispute in disputes:
            order = self._orders.by_id(dispute.order_id)
            if order is not None and self._can_view(order, session):
                visible.append(dispute)
        return visible

    def judge_dispute(
        self,
        session: Session,
        dispute_id: str,
        liable_party: DisputeLiableParty | str,
        compensation_cents: int,
        subsidy_cents: int,
        note: str,
    ) -> DisputeRecord:
        """平台裁决纠纷：记录责任方、追偿/补贴金额并写审计日志（REQ-019）。"""
        require_permission(session, Permission.DISPUTE_JUDGE)
        dispute = self._disputes.by_id(dispute_id)
        if dispute is None:
            raise NotFoundError(f"纠纷不存在：{dispute_id}")
        if dispute.is_judged():
            raise BusinessRuleError("该纠纷已裁决，不能重复处理")
        party = self._parse_liable_party(liable_party)
        if compensation_cents < 0 or subsidy_cents < 0:
            raise ValidationError("追偿/补贴金额不能为负")
        order = self._orders.must_get(dispute.order_id)
        if compensation_cents > order.payable_cents:
            raise ValidationError(
                f"追偿金额不能超过订单实付 {order.payable_cents / 100:.2f} 元"
            )
        moment = self._clock.now()
        dispute.judge(party, compensation_cents, subsidy_cents, session.user_id, moment)
        with self._db.transaction():
            self._disputes.update(dispute)
            self._logs.append(
                OperationLog(
                    log_id=new_log_id(moment),
                    actor_id=session.user_id,
                    actor_role=session.role,
                    action="dispute.judge",
                    target_type="dispute",
                    target_id=dispute.dispute_id,
                    before_state="待处理",
                    after_state="已处理",
                    detail=(
                        f"责任方：{party.value}；追偿 {compensation_cents / 100:.2f} 元；"
                        f"补贴 {subsidy_cents / 100:.2f} 元；{note.strip() or '无备注'}"
                    ),
                    created_at=moment,
                ),
                order_id=order.order_id,
                shop_id=order.shop_id,
            )
        return dispute

    # ---- 内部辅助 ----

    def _shop_of(self, order_id: str) -> str:
        """订单所属店铺 ID（订单不存在时返回空串，便于过滤掉脏数据）。"""
        order = self._orders.by_id(order_id)
        return order.shop_id if order is not None else ""

    @staticmethod
    def _can_view(order: Order, session: Session) -> bool:
        """判断当前会话能否看到某订单对应的纠纷。"""
        if session.role is Role.CUSTOMER:
            return order.customer_id == session.user_id
        if session.role is Role.MERCHANT:
            return order.shop_id == session.shop_id
        if session.role is Role.COURIER:
            return order.courier_id == session.user_id
        return False

    @staticmethod
    def _parse_liable_party(liable_party: DisputeLiableParty | str) -> DisputeLiableParty:
        """接受枚举或中文值，统一转成 :class:`DisputeLiableParty`。"""
        if isinstance(liable_party, DisputeLiableParty):
            return liable_party
        try:
            return DisputeLiableParty(liable_party)
        except ValueError as exc:
            raise ValidationError(f"未知的责任方：{liable_party}") from exc
