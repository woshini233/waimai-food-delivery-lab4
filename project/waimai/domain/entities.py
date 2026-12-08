"""领域实体：与实验二 UML 类图 P1~P4 包一一对应（20 个类，其中 4 个角色继承 User）。

约定：

* 实体只持有数据与**纯业务计算**（小计、是否售罄、是否已制作完成等），
  不碰数据库、不碰 Qt、不执行状态迁移（迁移统一交给 :mod:`waimai.domain.state_machine`）。
* 金额字段一律用 **整数分**（``*_cents``），避免浮点误差；展示层负责转元。
* 时间字段用 ``datetime``，由数据层负责与 ISO8601 文本互转。
* 所有实体在 ``__post_init__`` 中做基本校验，非法数据抛 :class:`ValidationError`。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, datetime
from typing import ClassVar

from waimai.domain.config_spec import (
    ACCEPT_TIMEOUT_KEY as _ACCEPT_TIMEOUT_KEY,
    ACCEPT_TIMEOUT_RANGE as _ACCEPT_TIMEOUT_RANGE,
    AUTO_COMPLETE_KEY as _AUTO_COMPLETE_KEY,
    AUTO_COMPLETE_RANGE as _AUTO_COMPLETE_RANGE,
    PAY_TIMEOUT_KEY as _PAY_TIMEOUT_KEY,
    PAY_TIMEOUT_RANGE as _PAY_TIMEOUT_RANGE,
)
from waimai.domain.enums import (
    DisputeLiableParty,
    OrderStatus,
    PaymentMethod,
    Permission,
    RefundType,
    Role,
)
from waimai.domain.errors import BusinessRuleError, ValidationError
from waimai.domain.rules import COURIER_MAX_ACTIVE_ORDERS, role_permissions

# ---------------------------------------------------------------------------
# P1 用户与权限
# ---------------------------------------------------------------------------


@dataclass
class User:
    """用户基类（UML ``User``）：手机号登录、角色、状态、强制改密标记（REQ-001/002）。"""

    user_id: str
    phone: str
    name: str
    role: Role
    password_hash: str
    is_active: bool = True
    must_change_password: bool = False
    created_at: datetime | None = None

    def __post_init__(self) -> None:
        # user_id 允许为空串：新建账号时由数据库分配主键，服务层拿到仓储返回值后再回填
        self._validate_phone()

    def _validate_phone(self) -> None:
        """手机号必须是 11 位数字且以 1 开头（REQ-001）。"""
        if not (len(self.phone) == 11 and self.phone.isdigit() and self.phone.startswith("1")):
            raise ValidationError(f"手机号格式不正确：{self.phone}")

    def can_login(self) -> bool:
        """账号是否允许登录：未被禁用（REQ-002）。"""
        return self.is_active

    def display_name(self) -> str:
        """``名称（角色）``，用于日志与标题栏。"""
        return f"{self.name}（{self.role.value}）"


@dataclass
class Customer(User):
    """顾客（UML ``Customer``）：默认收货地址、下单/取消/确认收货/评价。"""

    default_address: str = ""
    role: Role = field(default=Role.CUSTOMER, init=False)

    def require_address(self) -> str:
        """下单前必须填写收货地址（REQ-007）。"""
        address = self.default_address.strip()
        if not address:
            raise BusinessRuleError("请先填写默认收货地址再下单")
        return address


@dataclass
class Merchant(User):
    """商家（UML ``Merchant``）：所属店铺，接单/拒单/标记制作完成/改价。"""

    shop_id: str = ""
    role: Role = field(default=Role.MERCHANT, init=False)


@dataclass
class Courier(User):
    """配送员（UML ``Courier``）：在线状态与在途单数（REQ-012）。"""

    online: bool = True
    active_order_count: int = 0
    role: Role = field(default=Role.COURIER, init=False)

    def can_grab(self) -> bool:
        """在线且未超过在途上限（上限见 :data:`waimai.domain.rules.COURIER_MAX_ACTIVE_ORDERS`）。"""
        return self.online and self.active_order_count < COURIER_MAX_ACTIVE_ORDERS


@dataclass
class Admin(User):
    """平台管理员（UML ``Admin``）：账号管理、参数配置、纠纷裁决（REQ-026~030）。"""

    role: Role = field(default=Role.ADMIN, init=False)


# ---------------------------------------------------------------------------
# P2 店铺与商品
# ---------------------------------------------------------------------------


@dataclass
class Shop:
    """店铺（UML ``Shop``）：营业时间、营业状态、配送与包装费（REQ-003/025）。"""

    shop_id: str
    name: str
    owner_id: str
    address: str = ""
    description: str = ""
    open_time: str = "09:00"
    close_time: str = "21:00"
    is_open: bool = True
    min_order_cents: int = 0
    delivery_fee_cents: int = 300
    packing_fee_cents: int = 100

    def __post_init__(self) -> None:
        if not self.name:
            raise ValidationError("店铺名称不能为空")
        for fee in (self.min_order_cents, self.delivery_fee_cents, self.packing_fee_cents):
            if fee < 0:
                raise ValidationError("费用不能为负数")

    def accepting_orders(self, now: datetime) -> bool:
        """是否可接新单：人工营业状态为开，且当前时刻在营业时间窗内（REQ-003）。"""
        if not self.is_open:
            return False
        try:
            start_h, start_m = (int(part) for part in self.open_time.split(":"))
            end_h, end_m = (int(part) for part in self.close_time.split(":"))
        except ValueError as exc:  # pragma: no cover - 数据由校验器保证
            raise ValidationError(f"营业时间格式非法：{self.open_time}~{self.close_time}") from exc
        current = now.hour * 60 + now.minute
        begin = start_h * 60 + start_m
        end = end_h * 60 + end_m
        if begin <= end:
            return begin <= current <= end
        return current >= begin or current <= end  # 跨零点营业（如 18:00~02:00）

    def switch(self, is_open: bool) -> None:
        """切换营业状态（REQ-025）。"""
        self.is_open = is_open


@dataclass
class Dish:
    """菜品（UML ``Dish``）：上下架、改价（REQ-004/006/015）。"""

    dish_id: str
    shop_id: str
    name: str
    price_cents: int
    category: str = "主食"
    description: str = ""
    is_on_sale: bool = True
    sales_count: int = 0

    def __post_init__(self) -> None:
        if not self.name:
            raise ValidationError("菜品名称不能为空")
        if self.price_cents <= 0:
            raise ValidationError("菜品价格必须大于 0")

    def change_price(self, new_price_cents: int) -> int:
        """改价并返回旧价（REQ-006）。已下单订单的明细为快照，不受影响（REQ-008）。"""
        if new_price_cents <= 0:
            raise ValidationError("新价格必须大于 0")
        old_price = self.price_cents
        self.price_cents = new_price_cents
        return old_price

    def put_on_sale(self) -> None:
        """上架（REQ-004）。"""
        self.is_on_sale = True

    def take_off_sale(self) -> None:
        """下架（REQ-004）：下架后顾客端不再展示，已下单订单不受影响。"""
        self.is_on_sale = False


@dataclass
class DishStock:
    """菜品按日库存（UML ``DishStock``）：同店 + 同菜 + 同日唯一（REQ-005/024）。"""

    shop_id: str
    dish_id: str
    stock_date: date
    qty: int

    def __post_init__(self) -> None:
        if self.qty < 0:
            raise ValidationError("库存数量不能为负")

    def is_sold_out(self) -> bool:
        """是否售罄（REQ-005）。"""
        return self.qty <= 0

    def can_deduct(self, count: int) -> bool:
        """库存是否足够扣减 ``count`` 份（REQ-009）。"""
        if count <= 0:
            raise ValidationError("扣减数量必须为正")
        return self.qty >= count

    def deduct(self, count: int) -> int:
        """扣减库存并返回扣后数量；不足时抛 :class:`BusinessRuleError`。"""
        if not self.can_deduct(count):
            raise BusinessRuleError(f"库存不足：剩余 {self.qty}，需要 {count}")
        self.qty -= count
        return self.qty

    def replenish(self, count: int) -> int:
        """回补库存（取消订单或补货时调用）并返回补后数量（REQ-005/018）。"""
        if count <= 0:
            raise ValidationError("回补数量必须为正")
        self.qty += count
        return self.qty


# ---------------------------------------------------------------------------
# P3 交易
# ---------------------------------------------------------------------------


@dataclass
class CartItem:
    """购物车项（UML ``CartItem``）：菜品引用 + 数量。"""

    dish_id: str
    dish_name: str
    unit_price_cents: int
    qty: int

    def __post_init__(self) -> None:
        if self.qty <= 0:
            raise ValidationError("购物车数量必须为正")

    def subtotal_cents(self) -> int:
        """小计 = 单价 × 数量。"""
        return self.unit_price_cents * self.qty

    def change_qty(self, qty: int) -> None:
        """修改数量，``qty`` 必须为正；删除请用购物车的方法（REQ-007）。"""
        if qty <= 0:
            raise ValidationError("购物车数量必须为正")
        self.qty = qty


@dataclass
class Cart:
    """购物车（UML ``Cart``）：一个顾客一个购物车，只含同一店铺的菜品。"""

    cart_id: str
    customer_id: str
    shop_id: str = ""
    items: list[CartItem] = field(default_factory=list)

    def total_cents(self) -> int:
        """购物车合计（不含配送费/包装费）。"""
        return sum(item.subtotal_cents() for item in self.items)

    def total_qty(self) -> int:
        """合计份数。"""
        return sum(item.qty for item in self.items)

    def add(self, dish: Dish, qty: int) -> CartItem:
        """加入菜品；同一菜品累加数量（REQ-007）。跨店时要求先清空。"""
        if qty <= 0:
            raise ValidationError("购买数量必须为正")
        if self.shop_id and self.shop_id != dish.shop_id and self.items:
            raise BusinessRuleError("购物车只能包含同一店铺的菜品，请先清空购物车")
        self.shop_id = dish.shop_id
        for item in self.items:
            if item.dish_id == dish.dish_id:
                item.change_qty(item.qty + qty)
                item.unit_price_cents = dish.price_cents
                return item
        item = CartItem(dish.dish_id, dish.name, dish.price_cents, qty)
        self.items.append(item)
        return item

    def remove(self, dish_id: str) -> None:
        """移除某菜品。"""
        self.items = [item for item in self.items if item.dish_id != dish_id]

    def clear(self) -> None:
        """清空购物车（下单成功后调用）。"""
        self.items.clear()
        self.shop_id = ""


@dataclass
class OrderItem:
    """订单明细（UML ``OrderItem``）：只存下单瞬间的菜名/单价快照（REQ-008）。"""

    order_id: str
    dish_id: str
    dish_name_snapshot: str
    unit_price_cents_snapshot: int
    qty: int
    subtotal_cents: int

    def __post_init__(self) -> None:
        if self.qty <= 0:
            raise ValidationError("订单明细数量必须为正")
        if self.subtotal_cents != self.unit_price_cents_snapshot * self.qty:
            raise ValidationError("订单明细小计必须等于单价快照 × 数量")

    @classmethod
    def from_cart_item(cls, order_id: str, item: CartItem) -> OrderItem:
        """由购物车项生成明细：此刻冻结价格快照（REQ-008）。"""
        return cls(
            order_id=order_id,
            dish_id=item.dish_id,
            dish_name_snapshot=item.dish_name,
            unit_price_cents_snapshot=item.unit_price_cents,
            qty=item.qty,
            subtotal_cents=item.subtotal_cents(),
        )


@dataclass
class Order:
    """订单（UML ``Order``）：11 状态 + 价格快照 + 两个定时阈值锚点（REQ-008~022）。"""

    order_id: str
    request_no: str
    customer_id: str
    shop_id: str
    shop_name_snapshot: str
    status: OrderStatus
    goods_total_cents: int
    delivery_fee_cents: int
    packing_fee_cents: int
    payable_cents: int
    delivery_address: str
    courier_id: str | None = None
    payment_method: PaymentMethod | None = None
    discount_cents: int = 0
    remark: str = ""
    items: list[OrderItem] = field(default_factory=list)
    created_at: datetime | None = None
    payment_deadline_at: datetime | None = None
    paid_at: datetime | None = None
    accepted_at: datetime | None = None
    manufactured_at: datetime | None = None
    dispatch_ready_at: datetime | None = None
    dispatch_timeout_notified_at: datetime | None = None
    delivered_at: datetime | None = None
    completed_at: datetime | None = None
    cancelled_at: datetime | None = None
    refunded_at: datetime | None = None
    cancel_reason: str = ""

    def __post_init__(self) -> None:
        if not self.order_id or not self.request_no:
            raise ValidationError("订单 ID 与幂等请求号不能为空")
        for amount in (
            self.goods_total_cents,
            self.delivery_fee_cents,
            self.packing_fee_cents,
            self.discount_cents,
        ):
            if amount < 0:
                raise ValidationError("订单金额不能为负")

    # ---- 金额 ----

    def compute_payable(self) -> int:
        """应付 = 商品合计 + 配送费 + 包装费 - 优惠，且不低于 0。"""
        total = (
            self.goods_total_cents
            + self.delivery_fee_cents
            + self.packing_fee_cents
            - self.discount_cents
        )
        return max(total, 0)

    # ---- 状态查询 ----

    def is_final(self) -> bool:
        """是否终态（不再流转）。"""
        return self.status.is_final

    def is_manufactured(self) -> bool:
        """商家是否已标记制作完成 —— **库存回补的唯一分界**（REQ-018）。

        刻意不用 ``status`` 判断：订单进入「退款中/已退款/配送失败」后，
        状态本身已丢失「是否点过制作完成」的信息，只有 ``manufactured_at`` 忠实保留。
        """
        return self.manufactured_at is not None

    def should_restock_on_refund(self) -> bool:
        """退款时是否回补库存：未标记制作完成 → 回补；已标记 → 不回补（REQ-018）。"""
        return not self.is_manufactured()

    def can_change_price(self) -> bool:
        """是否可改价：仅「已支付待接单」且接单后价格锁死（REQ-015）。"""
        return self.status is OrderStatus.PAID_WAITING_ACCEPT

    def can_request_refund(self) -> bool:
        """是否可申请退款：制作中 / 待配送 / 配送中（状态图 S3/S4/S5→S9）。"""
        return self.status.is_refundable

    def can_confirm_receipt(self) -> bool:
        """是否可确认收货：已送达（REQ-022）。"""
        return self.status is OrderStatus.DELIVERED

    def belongs_to(self, user_id: str) -> bool:
        """订单是否属于该顾客（数据范围校验）。"""
        return self.customer_id == user_id

    def summary_line(self) -> str:
        """``订单号 状态 实付金额``，用于列表与日志。"""
        return f"{self.order_id} {self.status.value} ￥{self.payable_cents / 100:.2f}"


@dataclass
class PriceChangeRequest:
    """改价申请（UML ``PriceChangeRequest``）：仅待接单可发起，顾客确认后补差/退回（REQ-015）。"""

    request_id: str
    order_id: str
    old_payable_cents: int
    new_payable_cents: int
    requested_by: str
    confirmed: bool | None = None
    created_at: datetime | None = None
    confirmed_at: datetime | None = None
    note: str = ""

    def delta_cents(self) -> int:
        """差额：正数为涨价（顾客补差），负数为降价（原路退回）。"""
        return self.new_payable_cents - self.old_payable_cents

    def is_increase(self) -> bool:
        """是否涨价。"""
        return self.delta_cents() > 0

    def confirm(self, accepted: bool, at: datetime) -> None:
        """记录顾客确认结果。"""
        self.confirmed = accepted
        self.confirmed_at = at


# ---------------------------------------------------------------------------
# P4 履约、售后与支撑
# ---------------------------------------------------------------------------


@dataclass
class DeliveryRecord:
    """配送记录（UML ``DeliveryRecord``）：抢单/取餐/送达/失败时间点（REQ-012/019/020）。"""

    delivery_id: str
    order_id: str
    courier_id: str
    assign_type: str = "抢单"
    status: str = "待取餐"
    grabbed_at: datetime | None = None
    picked_up_at: datetime | None = None
    delivered_at: datetime | None = None
    failed_at: datetime | None = None
    fail_reason: str = ""

    def mark_picked_up(self, at: datetime) -> None:
        """记录取餐时间。"""
        self.picked_up_at = at

    def mark_delivered(self, at: datetime) -> None:
        """记录送达时间。"""
        self.delivered_at = at

    def mark_failed(self, at: datetime, reason: str) -> None:
        """记录配送失败原因（REQ-020）。"""
        self.failed_at = at
        self.fail_reason = reason


@dataclass
class RefundRecord:
    """退款记录（UML ``RefundRecord``）：类型决定是否回补库存（REQ-016~018）。"""

    refund_id: str
    order_id: str
    amount_cents: int
    refund_type: RefundType
    reason: str
    restock: bool
    operator_id: str = ""
    created_at: datetime | None = None
    arrived_at: datetime | None = None
    refunded: bool = False

    def __post_init__(self) -> None:
        if self.amount_cents < 0:
            raise ValidationError("退款金额不能为负")
        if self.refund_type.restock != self.restock:
            raise ValidationError("是否回补库存必须与退款类型一致（REQ-018）")

    def mark_arrived(self, at: datetime) -> None:
        """标记退款到账（S9→S10）。"""
        self.arrived_at = at
        self.refunded = True


@dataclass
class Review:
    """评价（UML ``Review``）：1~5 星 + 文字，仅已完成订单可评（REQ-023）。"""

    review_id: str
    order_id: str
    customer_id: str
    shop_id: str
    level: int
    content: str = ""
    created_at: datetime | None = None

    def __post_init__(self) -> None:
        if not 1 <= self.level <= 5:
            raise ValidationError("评分必须在 1~5 星之间")


@dataclass
class DisputeRecord:
    """纠纷记录（UML ``DisputeRecord``）：责任方 + 追偿/补贴（REQ-019/020）。"""

    dispute_id: str
    order_id: str
    complainant_id: str
    reason: str
    dispute_type: str = "配送失败"
    liable_party: DisputeLiableParty | None = None
    compensation_cents: int = 0
    subsidy_cents: int = 0
    judged_by: str = ""
    created_at: datetime | None = None
    judged_at: datetime | None = None
    status: str = "待处理"

    def judge(
        self,
        liable_party: DisputeLiableParty,
        compensation_cents: int,
        subsidy_cents: int,
        judged_by: str,
        at: datetime,
    ) -> None:
        """平台裁决：记录责任方、追偿金额与补贴金额（REQ-019）。"""
        if compensation_cents < 0 or subsidy_cents < 0:
            raise ValidationError("追偿/补贴金额不能为负")
        self.liable_party = liable_party
        self.compensation_cents = compensation_cents
        self.subsidy_cents = subsidy_cents
        self.judged_by = judged_by
        self.judged_at = at
        self.status = "已处理"

    def is_judged(self) -> bool:
        """是否已裁决。"""
        return self.liable_party is not None


@dataclass
class OperationLog:
    """操作日志（UML ``OperationLog``）：操作人、动作、前后状态、成败（REQ-027/028）。"""

    log_id: str
    actor_id: str
    actor_role: Role
    action: str
    target_type: str
    target_id: str
    before_state: str = ""
    after_state: str = ""
    detail: str = ""
    created_at: datetime | None = None
    success: bool = True

    def describe(self) -> str:
        """一行日志文本，用于管理端日志表格。"""
        transition = f" {self.before_state}→{self.after_state}" if self.after_state else ""
        flag = "成功" if self.success else "失败"
        return f"[{flag}] {self.actor_role.value} {self.action}{transition}｜{self.detail}"


@dataclass
class SystemConfig:
    """系统参数（UML ``SystemConfig``）：两个时间阈值 + 范围校验（REQ-013/022/029）。"""

    key: str
    value: int
    description: str = ""
    updated_at: datetime | None = None
    updated_by: str = ""

    #: 超时未接单阈值允许范围（分钟，含端点，步长 1）
    ACCEPT_TIMEOUT_RANGE: ClassVar[tuple[int, int]] = _ACCEPT_TIMEOUT_RANGE
    #: 送达后自动完成允许范围（小时，含端点）
    AUTO_COMPLETE_RANGE: ClassVar[tuple[int, int]] = _AUTO_COMPLETE_RANGE
    #: 超时未接单配置键
    KEY_ACCEPT_TIMEOUT: ClassVar[str] = _ACCEPT_TIMEOUT_KEY
    #: 自动完成配置键
    KEY_AUTO_COMPLETE: ClassVar[str] = _AUTO_COMPLETE_KEY
    #: 待支付超时配置键
    KEY_PAY_TIMEOUT: ClassVar[str] = _PAY_TIMEOUT_KEY

    def is_within_range(self) -> bool:
        """参数值是否落在合法区间内（REQ-013/022）。"""
        limits = self.limits_for(self.key)
        if limits is None:
            return True
        low, high = limits
        return low <= self.value <= high

    @classmethod
    def limits_for(cls, key: str) -> tuple[int, int] | None:
        """返回配置键的合法范围；未知键返回 ``None``。"""
        mapping = {
            cls.KEY_PAY_TIMEOUT: _PAY_TIMEOUT_RANGE,
            cls.KEY_ACCEPT_TIMEOUT: cls.ACCEPT_TIMEOUT_RANGE,
            cls.KEY_AUTO_COMPLETE: cls.AUTO_COMPLETE_RANGE,
        }
        return mapping.get(key)


# ---------------------------------------------------------------------------
# 会话（跨层传递的登录态，不落库）
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Session:
    """登录会话：仅存在内存中，关窗即登出（REQ-002）。"""

    user_id: str
    name: str
    role: Role
    phone: str
    shop_id: str = ""
    must_change_password: bool = False
    login_at: datetime | None = None

    def permissions(self) -> frozenset[Permission]:
        """该角色拥有的权限码集合（数据来自 :mod:`waimai.domain.rules`）。"""
        return role_permissions(self.role)

    @property
    def event_actor(self) -> str:
        """审计日志中的操作人标识：``user_id``。"""
        return self.user_id
