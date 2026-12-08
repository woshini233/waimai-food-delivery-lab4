"""订单服务（M3/M4 用例层）：下单、支付、取消、确认收货、评价与改价。

* **下单**：一个事务内完成「扣库存 → 写订单与明细快照 → 累加销量 → 清空购物车 → 幂等登记 → 审计日志」；
  ``request_no`` 重复提交时直接返回已有订单（REQ-023 防重复下单）。
* **状态迁移**：一律委托 :class:`~waimai.services.flow_service.OrderFlowService`，
  本服务只负责前置校验与支付网关交互。
* **改价**：仅「已支付待接单」窗口可发起；顾客确认后由状态机自环更新应付金额（REQ-015）。
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta

from waimai.data.database import Database
from waimai.data.repositories import (
    CartRepository,
    ConfigRepository,
    DishRepository,
    IdempotencyRepository,
    LogRepository,
    OrderRepository,
    PriceChangeRepository,
    ReviewRepository,
    StockRepository,
)
from waimai.domain.config_spec import PAY_TIMEOUT_KEY
from waimai.domain.entities import (
    OperationLog,
    Order,
    OrderItem,
    PriceChangeRequest,
    Review,
    Session,
)
from waimai.domain.enums import OrderEvent, OrderStatus, PaymentMethod, Permission
from waimai.domain.errors import (
    BusinessRuleError,
    DuplicateRequestError,
    NotFoundError,
    PaymentError,
    ValidationError,
)
from waimai.domain.rules import (
    require_permission,
    require_same_customer,
    require_shop_owner,
)
from waimai.domain.state_machine import INITIAL_STATUS
from waimai.infra.clock import Clock
from waimai.infra.ids import REVIEW, new_id, new_log_id, new_order_id
from waimai.ports import IPay
from waimai.services.cart_service import CartService
from waimai.services.flow_service import OrderFlowService
from waimai.services.views import OrderDetail


class OrderService:
    """顾客下单与全角色订单操作（M3/M4）。"""

    def __init__(  # pylint: disable=too-many-arguments,too-many-locals
        self,
        db: Database,
        carts: CartRepository,
        orders: OrderRepository,
        dishes: DishRepository,
        stocks: StockRepository,
        price_changes: PriceChangeRepository,
        reviews: ReviewRepository,
        configs: ConfigRepository,
        idempotency: IdempotencyRepository,
        logs: LogRepository,
        cart_service: CartService,
        flow: OrderFlowService,
        pay: IPay,
        clock: Clock,
    ) -> None:
        self._db = db
        self._carts = carts
        self._orders = orders
        self._dishes = dishes
        self._stocks = stocks
        self._price_changes = price_changes
        self._reviews = reviews
        self._configs = configs
        self._idempotency = idempotency
        self._logs = logs
        self._cart_service = cart_service
        self._flow = flow
        self._pay = pay
        self._clock = clock

    # ---- 下单与支付 ----

    def place_order(
        self,
        session: Session,
        request_no: str,
        address: str,
        remark: str = "",
    ) -> Order:
        """把购物车提交为订单（状态从「待支付」开始），返回新订单。"""
        require_permission(session, Permission.ORDER_CREATE)
        if not request_no:
            raise ValidationError("缺少下单请求号")
        if not address.strip():
            raise ValidationError("请填写配送地址")
        repeated = self._orders.by_request_no(request_no)
        if repeated is not None:
            return repeated
        cart = self._carts.load(session.user_id)
        if not cart.items:
            # 并发重复提交的第二个请求可能在上面的幂等查询之后、这里之前
            # 被第一个请求清空了购物车（D11）：再查一次幂等表，命中就返回原单，
            # 不要误报「购物车是空的」。
            repeated = self._orders.by_request_no(request_no)
            if repeated is not None:
                return repeated
            raise ValidationError("购物车是空的")
        view = self._cart_service.build_view(cart)
        if view.warnings:
            raise ValidationError("；".join(view.warnings))
        shop = view.shop
        if shop is None:  # pragma: no cover - 空购物车已提前拦截
            raise NotFoundError("店铺不存在")
        moment = self._clock.now()
        order_no = new_order_id(moment)
        items = [OrderItem.from_cart_item(order_no, item) for item in cart.items]
        order = Order(
            order_id=order_no,
            request_no=request_no,
            customer_id=session.user_id,
            shop_id=shop.shop_id,
            shop_name_snapshot=shop.name,
            status=INITIAL_STATUS,
            goods_total_cents=view.goods_total_cents,
            delivery_fee_cents=view.delivery_fee_cents,
            packing_fee_cents=view.packing_fee_cents,
            payable_cents=view.payable_cents,
            delivery_address=address.strip(),
            remark=remark.strip(),
            items=items,
            created_at=moment,
            payment_deadline_at=moment + timedelta(minutes=self._pay_timeout_minutes()),
        )
        day = moment.date()
        try:
            with self._db.transaction():
                # 缺陷 D11：幂等判定必须和「建单」在同一把写锁（BEGIN IMMEDIATE）内。
                # 原先只在事务外查一次，并发/重复提交时会撞 orders.request_no
                # 唯一约束，把 sqlite3.IntegrityError 抛到服务边界之外。
                repeated = self._orders.by_request_no(request_no)
                if repeated is not None:
                    return repeated
                for item in cart.items:
                    reserved = self._stocks.deduct(
                        shop.shop_id, item.dish_id, day, item.qty
                    )
                    if not reserved:
                        raise BusinessRuleError(
                            f"「{item.dish_name}」库存不足，下单失败"
                        )
                self._orders.create(order)
                for item in cart.items:
                    self._dishes.add_sales(item.dish_id, item.qty)
                self._carts.clear(session.user_id)
                self._idempotency.remember(request_no, order_no)
                self._write_log(
                    session, "创建订单", order_no, f"应付 {order.payable_cents} 分"
                )
        except sqlite3.IntegrityError as exc:
            # 事务已回滚（库存/购物车/日志都撤销），若并发方已提交同 request_no，
            # 直接返回那一单；否则转成业务异常，保证异常类型不越过服务边界。
            repeated = self._orders.by_request_no(request_no)
            if repeated is not None:
                return repeated
            raise DuplicateRequestError(request_no) from exc
        return self._orders.must_get(order_no)

    def pay(self, session: Session, order_id: str, method: PaymentMethod) -> Order:
        """模拟支付：调用支付网关成功后迁移到「已支付待接单」（REQ-010）。"""
        order = self._orders.must_get(order_id)
        require_same_customer(order, session)
        if order.status is not OrderStatus.PENDING_PAYMENT:
            raise BusinessRuleError("该订单当前不能支付")
        result = self._pay.charge(order, method)
        if not result.ok:
            raise PaymentError(result.message or "支付失败，请重试")
        with self._db.transaction():
            order.payment_method = method
            self._orders.save(order)
            self._flow.transition(order_id, OrderEvent.PAY, session,
                                 note=f"流水号 {result.transaction_no}")
        return self._orders.must_get(order_id)

    def cancel(self, session: Session, order_id: str, reason: str = "") -> Order:
        """顾客取消：待支付直接取消；已支付待接单走全额退款 + 回补（REQ-016）。"""
        order = self._orders.must_get(order_id)
        require_same_customer(order, session)
        if order.status is OrderStatus.PENDING_PAYMENT:
            event = OrderEvent.CANCEL_BY_CUSTOMER
        elif order.status is OrderStatus.PAID_WAITING_ACCEPT:
            event = OrderEvent.CANCEL_BEFORE_ACCEPT
        else:
            raise BusinessRuleError("已接单的订单不能直接取消，请申请售后")
        return self._flow.transition(order_id, event, session,
                                     note=reason or "顾客主动取消")

    def confirm_receipt(self, session: Session, order_id: str) -> Order:
        """顾客确认收货，订单完成（REQ-022）。"""
        order = self._orders.must_get(order_id)
        require_same_customer(order, session)
        return self._flow.transition(order_id, OrderEvent.CONFIRM_RECEIPT, session,
                                     note="顾客确认收货")

    # ---- 商家操作（状态机包装） ----

    def accept(self, session: Session, order_id: str) -> Order:
        """商家接单，价格自此锁死（REQ-011/015）。"""
        return self._flow.transition(order_id, OrderEvent.ACCEPT, session, note="商家接单")

    def reject(self, session: Session, order_id: str, reason: str) -> Order:
        """商家拒单：全额退款并回补库存（REQ-016）。"""
        return self._flow.transition(order_id, OrderEvent.REJECT, session,
                                     note=reason or "商家拒单")

    def mark_manufactured(self, session: Session, order_id: str) -> Order:
        """商家标记制作完成：★库存回补分界，此后退款不回补（REQ-018）。"""
        return self._flow.transition(order_id, OrderEvent.MARK_MANUFACTURED, session,
                                     note="商家标记制作完成")

    # ---- 改价 ----

    def request_price_change(
        self, session: Session, order_id: str, new_payable_cents: int, reason: str
    ) -> PriceChangeRequest:
        """商家在「已支付待接单」窗口发起改价（REQ-015）。"""
        require_permission(session, Permission.PRICE_CHANGE_REQUEST)
        order = self._orders.must_get(order_id)
        require_shop_owner(order, session.shop_id, session)
        if not order.can_change_price():
            raise BusinessRuleError("只有「已支付待接单」的订单可以改价")
        if new_payable_cents <= 0:
            raise ValidationError("改价后的应付金额必须大于 0")
        if new_payable_cents == order.payable_cents:
            raise ValidationError("改价金额与原金额相同")
        if self._price_changes.pending_for(order_id) is not None:
            raise BusinessRuleError("该订单已有待确认的改价申请")
        moment = self._clock.now()
        request = PriceChangeRequest(
            request_id="",
            order_id=order_id,
            old_payable_cents=order.payable_cents,
            new_payable_cents=new_payable_cents,
            requested_by=session.user_id,
            created_at=moment,
            note=reason.strip(),
        )
        with self._db.transaction():
            self._price_changes.create(request, order_id, order.shop_id)
            self._write_log(session, "发起改价", order_id,
                            f"{order.payable_cents} → {new_payable_cents} 分；{reason}")
        pending = self._price_changes.pending_for(order_id)
        if pending is None:  # pragma: no cover
            raise NotFoundError("改价申请创建失败")
        return pending

    def respond_price_change(
        self, session: Session, order_id: str, accept: bool
    ) -> Order:
        """顾客确认/拒绝改价：同意则由状态机自环更新应付金额。"""
        order = self._orders.must_get(order_id)
        require_same_customer(order, session)
        request = self._price_changes.pending_for(order_id)
        if request is None:
            raise NotFoundError("没有待确认的改价申请")
        if accept:
            return self._flow.transition(order_id, OrderEvent.PRICE_CHANGE_CONFIRMED,
                                         session, note=request.note or "顾客同意改价")
        with self._db.transaction():
            self._price_changes.respond(request.request_id, False, self._clock.now())
            self._write_log(session, "拒绝改价", order_id, request.note)
        return self._orders.must_get(order_id)

    # ---- 评价 ----

    def review(
        self, session: Session, order_id: str, level: int, content: str = ""
    ) -> Review:
        """订单完成后评价（REQ-024），一单一评。"""
        order = self._orders.must_get(order_id)
        require_same_customer(order, session)
        require_permission(session, Permission.REVIEW_CREATE)
        if order.status is not OrderStatus.COMPLETED:
            raise BusinessRuleError("订单完成后才能评价")
        if self._reviews.by_order(order_id) is not None:
            raise BusinessRuleError("该订单已评价过")
        if not 1 <= level <= 5:
            raise ValidationError("评分必须在 1~5 之间")
        moment = self._clock.now()
        review = Review(
            review_id=new_id(REVIEW, moment),
            order_id=order_id,
            customer_id=session.user_id,
            shop_id=order.shop_id,
            level=level,
            content=content.strip(),
            created_at=moment,
        )
        with self._db.transaction():
            self._reviews.create(review)
            self._write_log(session, "评价订单", order_id, f"{level} 星")
        return review

    # ---- 查询 ----

    def customer_orders(
        self, session: Session, statuses: list[OrderStatus] | None = None
    ) -> list[Order]:
        """顾客的订单列表（按下单时间倒序）。"""
        require_permission(session, Permission.ORDER_VIEW_OWN)
        return self._orders.list_for_customer(session.user_id, statuses)

    def shop_orders(
        self, session: Session, statuses: list[OrderStatus] | None = None
    ) -> list[Order]:
        """商家工作台：本店订单列表。"""
        require_permission(session, Permission.ORDER_VIEW_SHOP)
        if not session.shop_id:
            raise NotFoundError("当前账号尚未绑定店铺")
        return self._orders.list_for_shop(session.shop_id, statuses)

    def detail(self, session: Session, order_id: str) -> OrderDetail:
        """订单详情（含操作时间线），越权会抛 :class:`PermissionDeniedError`。"""
        order = self._flow.get(order_id, session)
        timeline = [
            (
                log.created_at.strftime("%m-%d %H:%M") if log.created_at else "",
                log.action,
                log.detail,
            )
            for log in self._logs.timeline(order_id)
        ]
        review = self._reviews.by_order(order_id)
        return OrderDetail(
            order=order,
            timeline=timeline,
            refund_note=order.cancel_reason,
            review_note=f"{review.level} 星 {review.content}" if review else "",
        )

    def pending_price_change(self, order_id: str) -> PriceChangeRequest | None:
        """该订单是否有待确认的改价申请（顾客端红点/弹窗用）。"""
        return self._price_changes.pending_for(order_id)

    # ---- 内部 ----

    def _pay_timeout_minutes(self) -> int:
        return self._configs.get_int(PAY_TIMEOUT_KEY, 15)

    def _write_log(
        self, session: Session, action: str, order_id: str, detail: str = ""
    ) -> None:
        moment = self._clock.now()
        log = OperationLog(
            log_id=new_log_id(moment),
            actor_id=session.user_id,
            actor_role=session.role,
            action=action,
            target_type="order",
            target_id=order_id,
            detail=detail or action,
            created_at=moment,
        )
        self._logs.append(log, order_id=order_id)
