"""应用装配：把仓储、服务与基础设施组装成界面可直接使用的 ``AppServices``。

UI 层只持有本容器的实例（见 ``docs/服务接口契约.md``），不自己 new 仓储或服务。
测试可以把 ``database``、``clock``、``pay`` 注入成内存库 / ``FakeClock`` / 沙箱支付网关。
"""

from __future__ import annotations

from ..data.database import Database
from ..data.repositories import (
    CartRepository,
    ConfigRepository,
    DeliveryRepository,
    DishRepository,
    DisputeRepository,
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
from ..infra.clock import Clock, SystemClock
from ..infra.config import AppConfig
from ..infra.payment import SimulatedPayGateway
from ..ports import IPay
from ..seed import seed_demo
from .aftersale_service import AfterSaleService
from .auth_service import AuthService
from .cart_service import CartService
from .catalog_service import CatalogService
from .config_service import ConfigService
from .dispatch_service import DispatchService
from .flow_service import OrderFlowService
from .order_service import OrderService
from .report_service import ReportService
from .scheduler import TimerScheduler


class AppServices:
    """一站式依赖容器：UI 与测试的唯一装配入口。"""

    def __init__(
        self,
        settings: AppConfig | None = None,
        database: Database | None = None,
        clock: Clock | None = None,
        pay: IPay | None = None,
        *,
        initialize: bool = True,
    ) -> None:
        self.settings = settings or AppConfig.default()
        self.clock = clock or SystemClock()
        self.db = database or Database(self.settings.db_path)
        if initialize:
            self.db.initialize()
        self.pay = pay or SimulatedPayGateway()

        # ---- 仓储（P4 数据访问）----
        self.users = UserRepository(self.db)
        self.shops = ShopRepository(self.db)
        self.dishes = DishRepository(self.db)
        self.stocks = StockRepository(self.db)
        self.carts = CartRepository(self.db)
        self.orders = OrderRepository(self.db)
        self.price_changes = PriceChangeRepository(self.db)
        self.deliveries = DeliveryRepository(self.db)
        self.refunds = RefundRepository(self.db)
        self.reviews = ReviewRepository(self.db)
        self.disputes = DisputeRepository(self.db)
        self.logs = LogRepository(self.db)
        self.configs = ConfigRepository(self.db)
        self.idempotency = IdempotencyRepository(self.db)

        # ---- 服务（M1~M7）----
        self.auth = AuthService(self.db, self.users, self.shops, self.logs, self.clock)
        self.flow = OrderFlowService(
            self.db,
            self.orders,
            self.stocks,
            self.refunds,
            self.deliveries,
            self.price_changes,
            self.logs,
            self.pay,
            self.clock,
        )
        self.catalog = CatalogService(
            self.db, self.shops, self.dishes, self.stocks, self.reviews, self.logs, self.clock
        )
        self.cart = CartService(
            self.db, self.carts, self.dishes, self.shops, self.stocks, self.clock
        )
        self.order = OrderService(
            self.db,
            self.carts,
            self.orders,
            self.dishes,
            self.stocks,
            self.price_changes,
            self.reviews,
            self.configs,
            self.idempotency,
            self.logs,
            self.cart,
            self.flow,
            self.pay,
            self.clock,
        )
        self.dispatch = DispatchService(
            self.db, self.orders, self.deliveries, self.logs, self.flow, self.clock
        )
        self.aftersale = AfterSaleService(
            self.db, self.orders, self.refunds, self.disputes, self.logs, self.flow, self.clock
        )
        self.report = ReportService(self.db, self.orders, self.users, self.shops, self.logs)
        self.config = ConfigService(self.db, self.configs, self.logs, self.clock)
        self.scheduler = TimerScheduler(self.orders, self.configs, self.flow, self.clock)

    # ---- 生命周期 ----

    def seed_demo(self) -> bool:
        """写入演示数据；已初始化过则直接返回 ``False``。"""
        return seed_demo(self)

    def close(self) -> None:
        """关闭数据库连接（GUI 退出时调用）。"""
        self.scheduler.stop()
        self.db.close()
