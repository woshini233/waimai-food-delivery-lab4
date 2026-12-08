"""跨模块接口（对应实验二组件图的 IAuth / IStock / IOrderFlow / IDispatch / IPay）。

这些 ABC 是模块之间的**唯一**通信契约：

* 库存写入只允许经过 :class:`IStock`（M2 对外暴露），任何服务不得直接写 ``dish_stock`` 表；
* 订单状态只允许经过 :class:`IOrderFlow` 迁移（M4 对外暴露），其它服务不得改 ``orders.status``；
* 支付与退款只经过 :class:`IPay`（真实支付无资质，实现为模拟网关）；
* 登录态只由 :class:`IAuth` 产生，UI 层不接触密码哈希。

接口全部用 ``abc.ABC`` + ``@abstractmethod``，实现类在 ``waimai.services`` 与 ``waimai.infra`` 中，
测试用假实现（FakePhone 网关、内存仓储）替换，从而做到「领域层零依赖可测」。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, datetime

from waimai.domain.entities import Order, Session
from waimai.domain.enums import OrderEvent, PaymentMethod


@dataclass(frozen=True)
class PaymentResult:
    """模拟支付/退款的结果对象（支付网关只返回成功或失败 + 流水号）。"""

    ok: bool
    transaction_no: str
    amount_cents: int
    message: str = ""

    @property
    def display(self) -> str:
        """``成功：流水号`` 形式，供 UI 提示。"""
        state = "成功" if self.ok else "失败"
        return f"支付{state}（流水号 {self.transaction_no}）"


class IAuth(ABC):
    """M1 用户与权限对外接口：登录、登出、改密、当前会话。"""

    @abstractmethod
    def login(self, phone: str, password: str) -> Session:
        """校验手机号 + 密码，返回会话；失败抛 :class:`AuthError`。"""

    @abstractmethod
    def logout(self) -> None:
        """清除当前会话。"""

    @abstractmethod
    def change_password(self, session: Session, old_password: str, new_password: str) -> None:
        """修改密码；首登强制改密后清除 ``must_change_password``（REQ-002）。"""

    @abstractmethod
    def current_session(self) -> Session | None:
        """当前登录会话，未登录返回 ``None``。"""


class IStock(ABC):
    """M2 菜品库存对外接口：查询、扣减、回补、补货。"""

    @abstractmethod
    def available(self, shop_id: str, dish_id: str, on: date) -> int:
        """查询某日某菜剩余库存。"""

    @abstractmethod
    def reserve(self, shop_id: str, items: Sequence[tuple[str, int]], on: date) -> None:
        """按「菜品ID→份数」批量扣减；任一项不足则整单抛 :class:`InsufficientStockError`。"""

    @abstractmethod
    def release(self, order: Order) -> None:
        """取消类退款回补库存（只有未标记制作完成的订单才会调用，REQ-018）。"""

    @abstractmethod
    def top_up(self, shop_id: str, dish_id: str, qty: int, on: date) -> int:
        """商家补货，返回补后库存。"""


class IOrderFlow(ABC):
    """M4 订单履约对外接口：状态迁移与查询。"""

    @abstractmethod
    def transition(
        self,
        order_id: str,
        event: OrderEvent,
        actor: Session,
        note: str = "",
    ) -> Order:
        """执行一次合法状态迁移（含权限、事务、审计、库存/退款副作用）。"""

    @abstractmethod
    def can(self, order_id: str, event: OrderEvent, actor: Session) -> bool:
        """在不动数据的前提下判断「当前状态 + 权限」是否允许该事件（UI 按钮可用性）。"""

    @abstractmethod
    def get(self, order_id: str, actor: Session) -> Order:
        """按数据范围读取订单详情；越权抛 :class:`PermissionDeniedError`。"""


class IDispatch(ABC):
    """M5 配送调度对外接口：可抢单列表、抢单、送达、上报失败。"""

    @abstractmethod
    def dispatchable_orders(self, courier: Session) -> list[Order]:
        """待配送且可抢的订单列表（按等待时长倒序）。"""

    @abstractmethod
    def grab(self, order_id: str, courier: Session, now: datetime) -> Order:
        """抢单并取餐：S4→S5（状态图「配送员接单并取餐」）。"""

    @abstractmethod
    def deliver(self, order_id: str, courier: Session) -> Order:
        """点击送达：S5→S6（记录送达时间，启动 24h 自动完成）。"""

    @abstractmethod
    def report_failure(self, order_id: str, courier: Session, reason: str) -> Order:
        """上报配送失败：S5→S11（REQ-020），失败订单由平台裁决是否转退款。"""


class IPay(ABC):
    """支付网关接口（模拟实现，无真实资金流转）。"""

    @abstractmethod
    def charge(self, order: Order, method: PaymentMethod) -> PaymentResult:
        """向下单顾客收取订单应付金额。"""

    @abstractmethod
    def refund(self, order: Order, amount_cents: int, reason: str) -> PaymentResult:
        """原路退回指定金额（取消退款 / 售后退款共用）。"""
