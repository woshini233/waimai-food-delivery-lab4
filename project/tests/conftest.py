"""pytest 共享夹具：内存数据库、可注入时钟、数据工厂与仓储集合。

测试原则：

* 每个用例一个独立的 ``:memory:`` 库，互不污染；
* 时间统一走 :class:`FakeClock`，15 分钟 / 24 小时阈值可以「一秒跨过」；
* 工厂只构造「合法且贴近真实业务」的数据，避免每个用例重复写 SQL；
* 这里不导入 ``waimai.services.container``（容器尚未实现），只装配仓储与状态机。

对应实验三测试计划 G1/G2：领域规则与服务链路用这些夹具覆盖。
"""

from __future__ import annotations

import itertools
from collections.abc import Callable
from datetime import datetime, timedelta
from types import SimpleNamespace
from typing import Any

import pytest

from waimai.data.database import Database
from waimai.data.mappers import session_from_user
from waimai.data.repositories import (
    CartRepository,
    ConfigRepository,
    DeliveryRepository,
    DisputeRepository,
    DishRepository,
    IdempotencyRepository,
    LogRepository,
    OrderRepository,
    PriceChangeRepository,
    RefundRepository,
    ReviewRepository,
    ShopRepository,
    StockRepository,
    UserRepository,
)
from waimai.domain.entities import (
    Admin,
    Courier,
    Customer,
    Dish,
    Merchant,
    Order,
    OrderItem,
    Session,
    Shop,
    User,
)
from waimai.domain.enums import OrderStatus, Role
from waimai.domain.state_machine import OrderStateMachine
from waimai.infra.clock import FakeClock
from waimai.infra.payment import SimulatedPayGateway
from waimai.services.auth_service import AuthService
from waimai.services.aftersale_service import AfterSaleService
from waimai.services.cart_service import CartService
from waimai.services.catalog_service import CatalogService
from waimai.services.config_service import ConfigService
from waimai.services.dispatch_service import DispatchService
from waimai.services.flow_service import OrderFlowService
from waimai.services.order_service import OrderService
from waimai.services.report_service import ReportService
from waimai.services.scheduler import TimerScheduler

#: 测试统一的时间起点（与实验三测试计划一致）
START = datetime(2026, 1, 1, 10, 0, 0)

#: 默认收货地址（中文，验证中文路径/文本在数据链路中不掉字符）
DEFAULT_ADDRESS = "南京市栖霞区仙林大道 163 号"


@pytest.fixture()
def db() -> Database:
    """每个用例一个建好 16 张表的内存库，退出时关闭连接。"""
    database = Database.in_memory()
    database.initialize()
    try:
        yield database
    finally:
        database.close()


@pytest.fixture()
def clock() -> FakeClock:
    """默认从 ``2026-01-01 10:00`` 开始的假时钟，用例内可 advance/set_to。"""
    return FakeClock(START)


class Factory:
    """测试数据工厂：一次调用 = 一句可读的中文场景。"""

    def __init__(self, db: Database, clock: FakeClock) -> None:
        self.db = db
        self.clock = clock
        self.users = UserRepository(db)
        self.shops = ShopRepository(db)
        self.dishes = DishRepository(db)
        self.stocks = StockRepository(db)
        self.carts = CartRepository(db)
        self.orders = OrderRepository(db)
        self._phone_seq = itertools.count(1)
        self._order_seq = itertools.count(1)

    # ---- 内部工具 ----

    def _write(self, action: Callable[[], Any]) -> Any:
        """仓储写方法必须在事务内调用。"""
        with self.db.transaction():
            return action()

    def _next_phone(self) -> str:
        return f"139{next(self._phone_seq):08d}"

    # ---- 用户 ----

    def user(
        self,
        role: Role = Role.CUSTOMER,
        *,
        phone: str | None = None,
        name: str | None = None,
        password_hash: str = "pbkdf2$test$hash",
        is_active: bool = True,
        must_change_password: bool = False,
        default_address: str = DEFAULT_ADDRESS,
        online: bool = True,
    ) -> User:
        """建一个指定角色的用户并回读（商家回读后会带上 shop_id）。"""
        seq = next(self._phone_seq)
        phone = phone or f"139{seq:08d}"
        name = name or f"测试{role.value}{seq}"
        common: dict[str, Any] = {
            "user_id": "",
            "phone": phone,
            "name": name,
            "password_hash": password_hash,
            "is_active": is_active,
            "must_change_password": must_change_password,
            "created_at": self.clock.now(),
        }
        user: User
        if role is Role.CUSTOMER:
            user = Customer(default_address=default_address, **common)
        elif role is Role.MERCHANT:
            user = Merchant(shop_id="", **common)
        elif role is Role.COURIER:
            user = Courier(online=online, **common)
        else:
            user = Admin(**common)
        user_id = self._write(lambda: self.users.create(user, password_hash))
        loaded = self.users.by_id(user_id)
        assert loaded is not None
        return loaded

    # ---- 店铺 / 菜品 / 库存 ----

    def shop(
        self,
        owner_id: str,
        *,
        name: str = "仙林小厨",
        address: str = DEFAULT_ADDRESS,
        open_time: str = "09:00",
        close_time: str = "21:00",
        is_open: bool = True,
        delivery_fee_cents: int = 300,
        packing_fee_cents: int = 100,
    ) -> Shop:
        """建一家店铺并回读。"""
        shop = Shop(
            shop_id="",
            name=name,
            owner_id=owner_id,
            address=address,
            open_time=open_time,
            close_time=close_time,
            is_open=is_open,
            delivery_fee_cents=delivery_fee_cents,
            packing_fee_cents=packing_fee_cents,
        )
        shop_id = self._write(lambda: self.shops.create(shop))
        loaded = self.shops.by_id(shop_id)
        assert loaded is not None
        return loaded

    def dish(
        self,
        shop_id: str,
        *,
        name: str = "宫保鸡丁",
        price_cents: int = 2500,
        category: str = "热菜",
        is_on_sale: bool = True,
    ) -> Dish:
        """建一道菜并回读。"""
        dish = Dish(
            dish_id="",
            shop_id=shop_id,
            name=name,
            price_cents=price_cents,
            category=category,
            is_on_sale=is_on_sale,
        )
        dish_id = self._write(lambda: self.dishes.create(dish))
        loaded = self.dishes.by_id(dish_id)
        assert loaded is not None
        return loaded

    def stock(
        self,
        shop_id: str,
        dish_id: str,
        *,
        quantity: int = 10,
        on: Any = None,
    ) -> Any:
        """设置某日库存并回读（默认使用假时钟当天）。"""
        stock_date = on or self.clock.now().date()
        self._write(
            lambda: self.stocks.set_quantity(shop_id, dish_id, stock_date, quantity)
        )
        return self.stocks.get(shop_id, dish_id, stock_date)

    # ---- 订单（只构造实体，落库用 save_order） ----

    def order(
        self,
        customer_id: str,
        shop_id: str,
        *,
        status: OrderStatus = OrderStatus.PENDING_PAYMENT,
        items: list[tuple[Dish, int]] | None = None,
        shop_name: str = "仙林小厨",
        request_no: str | None = None,
        **overrides: Any,
    ) -> Order:
        """构造一张订单实体（不落库）：金额按明细汇总，时间取假时钟。"""
        order_items: list[OrderItem] = []
        goods_total = 0
        for dish, qty in items or []:
            subtotal = dish.price_cents * qty
            goods_total += subtotal
            order_items.append(
                OrderItem(
                    order_id="",
                    dish_id=dish.dish_id,
                    dish_name_snapshot=dish.name,
                    unit_price_cents_snapshot=dish.price_cents,
                    qty=qty,
                    subtotal_cents=subtotal,
                )
            )
        seq = next(self._order_seq)
        order = Order(
            order_id=f"OD20260101{seq:04d}",
            request_no=request_no or f"REQ20260101{seq:04d}",
            customer_id=customer_id,
            shop_id=shop_id,
            shop_name_snapshot=shop_name,
            status=status,
            goods_total_cents=goods_total,
            delivery_fee_cents=300,
            packing_fee_cents=100,
            payable_cents=goods_total + 400,
            delivery_address=DEFAULT_ADDRESS,
            items=order_items,
            created_at=self.clock.now(),
            payment_deadline_at=self.clock.now() + timedelta(minutes=15),
        )
        for key, value in overrides.items():
            setattr(order, key, value)
        return order

    def save_order(self, order: Order) -> Order:
        """把订单与明细写入数据库，返回落库后的实体。"""
        with self.db.transaction():
            return self.orders.create(order)


@pytest.fixture()
def factory(db: Database, clock: FakeClock) -> Factory:
    """数据工厂：``factory.user()`` / ``shop()`` / ``dish()`` / ``stock()`` / ``order()``。"""
    return Factory(db, clock)


@pytest.fixture()
def services(db: Database, clock: FakeClock, factory: Factory) -> SimpleNamespace:
    """尚未有 AppServices 容器时的临时装配：仓储 + 状态机 + 假时钟。"""
    return SimpleNamespace(
        db=db,
        clock=clock,
        factory=factory,
        users=UserRepository(db),
        shops=ShopRepository(db),
        dishes=DishRepository(db),
        stocks=StockRepository(db),
        carts=CartRepository(db),
        orders=OrderRepository(db),
        state_machine=OrderStateMachine(),
    )


# ---------------------------------------------------------------------------
# 服务层夹具（task-10：auth / catalog / cart / order / flow）
# ---------------------------------------------------------------------------


@pytest.fixture()
def logs(db: Database) -> LogRepository:
    """审计日志仓储（查看订单时间线与登录/操作记录）。"""
    return LogRepository(db)


@pytest.fixture()
def session_of(factory: Factory):
    """由用户实体生成登录会话；商家会自动带上 shop_id。"""

    def build(user: User) -> Session:
        fresh = factory.users.by_id(user.user_id) or user
        shop_id = ""
        if fresh.role is Role.MERCHANT:
            shop_id = getattr(fresh, "shop_id", "") or ""
        return session_from_user(fresh, shop_id)

    return build


@pytest.fixture()
def pay() -> SimulatedPayGateway:
    """模拟支付网关；用例里可 ``pay.fail_next()`` 注入一次失败。"""
    return SimulatedPayGateway()


@pytest.fixture()
def auth(db: Database, factory: Factory, logs: LogRepository) -> AuthService:
    """认证服务（M1）。"""
    return AuthService(db, factory.users, factory.shops, logs, factory.clock)


@pytest.fixture()
def catalog(db: Database, factory: Factory, logs: LogRepository) -> CatalogService:
    """商品与库存服务（M2）。"""
    return CatalogService(
        db,
        factory.shops,
        factory.dishes,
        factory.stocks,
        ReviewRepository(db),
        logs,
        factory.clock,
    )


@pytest.fixture()
def cart_svc(db: Database, factory: Factory) -> CartService:
    """购物车服务（M3）。"""
    return CartService(
        db, factory.carts, factory.dishes, factory.shops, factory.stocks, factory.clock
    )


@pytest.fixture()
def flow_svc(
    db: Database, factory: Factory, logs: LogRepository, pay: SimulatedPayGateway
) -> OrderFlowService:
    """订单流转服务（M4）：状态迁移的唯一入口。"""
    return OrderFlowService(
        db,
        factory.orders,
        factory.stocks,
        RefundRepository(db),
        DeliveryRepository(db),
        PriceChangeRepository(db),
        logs,
        pay,
        factory.clock,
    )


@pytest.fixture()
def order_svc(
    db: Database,
    factory: Factory,
    logs: LogRepository,
    pay: SimulatedPayGateway,
    cart_svc: CartService,
    flow_svc: OrderFlowService,
) -> OrderService:
    """订单服务（M3/M4 用例层）。"""
    return OrderService(
        db,
        factory.carts,
        factory.orders,
        factory.dishes,
        factory.stocks,
        PriceChangeRepository(db),
        ReviewRepository(db),
        ConfigRepository(db),
        IdempotencyRepository(db),
        logs,
        cart_svc,
        flow_svc,
        pay,
        factory.clock,
    )


# ---------------------------------------------------------------------------
# 服务层夹具（task-12：dispatch / aftersale / report / config / scheduler）
# ---------------------------------------------------------------------------


@pytest.fixture()
def dispatch_svc(
    db: Database,
    factory: Factory,
    logs: LogRepository,
    flow_svc: OrderFlowService,
) -> DispatchService:
    """配送调度服务（M5）：抢单池、指派、送达与失败上报。"""
    return DispatchService(
        db,
        factory.orders,
        DeliveryRepository(db),
        logs,
        flow_svc,
        factory.clock,
    )


@pytest.fixture()
def aftersale_svc(
    db: Database,
    factory: Factory,
    logs: LogRepository,
    flow_svc: OrderFlowService,
) -> AfterSaleService:
    """售后与纠纷服务（M6）。"""
    return AfterSaleService(
        db,
        factory.orders,
        RefundRepository(db),
        DisputeRepository(db),
        logs,
        flow_svc,
        factory.clock,
    )


@pytest.fixture()
def report_svc(db: Database, factory: Factory, logs: LogRepository) -> ReportService:
    """统计报表与日志检索服务（M7）。"""
    return ReportService(db, factory.orders, factory.users, factory.shops, logs)


@pytest.fixture()
def config_svc(
    db: Database,
    factory: Factory,
    logs: LogRepository,
) -> ConfigService:
    """系统参数服务（管理端参数页）。"""
    return ConfigService(db, ConfigRepository(db), logs, factory.clock)


@pytest.fixture()
def scheduler(
    db: Database,
    factory: Factory,
    flow_svc: OrderFlowService,
) -> TimerScheduler:
    """超时调度器：直接调用 ``scan(now)``，不需要真实等待。"""
    return TimerScheduler(
        factory.orders, ConfigRepository(db), flow_svc, factory.clock
    )
