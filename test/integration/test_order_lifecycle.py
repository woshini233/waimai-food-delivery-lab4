"""集成测试：订单全生命周期（实验四·软件测试，自底向上 + 真实数据库）。

集成范围（**同一组测试串起 8 个模块**，均为真实实现、无 mock）：

===================  ============================================================
模块                 本测试中的作用
===================  ============================================================
``data.database``     ``Database.in_memory()``：真实 SQLite（16 张表 + 事务），
                      **不 mock 数据库层**；
``data.repositories`` 用户/店铺/菜品/库存/订单/退款/配送/日志/评价 等仓储，
                      每个断言都回读真实行；
``cart_service``      ``add()`` 加购 → ``build_view()`` 汇总金额、校验库存；
``order_service``     ``place_order()`` 建单扣库存、``pay()`` 调支付网关、
                      ``accept()`` / ``mark_manufactured()`` / ``confirm_receipt()``、
                      ``review()`` 评价；
``flow_service``      状态机迁移唯一入口：支付、接单、制作完成、送达、确认收货、
                      取消退款，并在迁移时写审计日志 / 回补库存 / 写退款记录；
``dispatch_service``  ``pool()`` 抢单池 → ``grab()`` → ``deliver()``；
``aftersale_service`` ``request_refund()`` → ``approve_refund()`` →
                      ``mark_refund_arrived()``；
``report_service``    ``platform_dashboard()`` / ``shop_dashboard()`` 汇总核对；
``infra.payment``     ``SimulatedPayGateway``：真实走「扣款 / 退款」调用。
===================  ============================================================

与单元测试的区别（「跨模块」证据）：
单测只调用 ``parse_yuan`` 这类纯函数；这里的每个断言都依赖**多个模块协作后的副作用**：
购物车汇总（cart）→ 订单应付金额（order）→ 库存行（repositories）→
状态与时间戳（flow/statemachine）→ 配送记录（dispatch）→ 退款记录（aftersale）→
看板聚合（report）→ 审计日志（repositories）。任何一环被 mock 掉，断言都会失效。
"""

from __future__ import annotations

from datetime import datetime
from types import SimpleNamespace

import pytest

from waimai.data.database import Database
from waimai.data.mappers import session_from_user
from waimai.data.repositories import (
    DeliveryRepository,
    LogRepository,
    OrderRepository,
    RefundRepository,
    ReviewRepository,
)
from waimai.domain.enums import OrderStatus, PaymentMethod, Role
from waimai.infra.clock import FakeClock
from waimai.infra.payment import SimulatedPayGateway
from waimai.services.aftersale_service import AfterSaleService
from waimai.services.cart_service import CartService
from waimai.services.container import AppServices
from waimai.services.dispatch_service import DispatchService
from waimai.services.flow_service import OrderFlowService
from waimai.services.order_service import OrderService
from waimai.services.report_service import ReportService

#: 与实验三测试计划一致的时间起点，保证「下单当日库存行」可预测。
START = datetime(2026, 1, 1, 10, 0, 0)
DEFAULT_ADDRESS = "南京市栖霞区仙林大道 163 号"
PASSWORD = "Passw0rd1"
CUSTOMER_PHONE = "13800000001"

#: 菜品单价（分）与购买份数 → 商品小计 5000 分 + 配送 300 + 打包 100 = 5400 分。
DISH_PRICE_CENTS = 2500
BUY_QTY = 2
EXPECTED_PAYABLE = DISH_PRICE_CENTS * BUY_QTY + 300 + 100


@pytest.fixture()
def app() -> AppServices:
    """真实容器 + 内存 SQLite + 假时钟；每个用例独立库，结束即销毁。"""
    database = Database.in_memory()
    clock = FakeClock(START)
    services = AppServices(database=database, clock=clock)
    try:
        yield services
    finally:
        services.close()


@pytest.fixture()
def world(app: AppServices):
    """准备「1 店 1 菜 + 4 类用户」的世界，返回可直接调服务层的会话。"""
    factory = FactoryLike(app)
    admin = factory.user(Role.ADMIN)
    merchant = factory.user(Role.MERCHANT)
    shop = factory.shop(merchant.user_id)
    dish = factory.dish(shop.shop_id)
    factory.stock(shop.shop_id, dish.dish_id, quantity=10)
    courier = factory.user(Role.COURIER)

    customer_session = app.auth.register_customer(
        CUSTOMER_PHONE, PASSWORD, "集成测试顾客", DEFAULT_ADDRESS
    )
    return SimpleNamespace(
        app=app,
        factory=factory,
        customer=customer_session,
        courier=courier,
        courier_session=session_from_user(courier, ""),
        merchant_session=session_from_user(merchant, shop.shop_id),
        admin_session=session_from_user(admin, ""),
        shop=shop,
        dish=dish,
        stock_qty=lambda: stock_qty(app, shop.shop_id, dish.dish_id),
    )


class FactoryLike:
    """极简数据工厂：复用实验三 ``tests/conftest.py`` 的建数据方式（仓储直写）。"""

    def __init__(self, app: AppServices) -> None:
        self.app = app

    def _write(self, action):
        with self.app.db.transaction():
            return action()

    def user(self, role: Role):
        seq = len(self.app.users.list_users()) + 1
        phone = f"139{seq:08d}"
        from waimai.domain.entities import Admin, Courier, Customer, Merchant

        common = {
            "user_id": "",
            "phone": phone,
            "name": f"测试{role.value}{seq}",
            "password_hash": "pbkdf2$test$hash",
            "is_active": True,
            "must_change_password": False,
            "created_at": self.app.clock.now(),
        }
        if role is Role.CUSTOMER:
            entity = Customer(default_address=DEFAULT_ADDRESS, **common)
        elif role is Role.MERCHANT:
            entity = Merchant(shop_id="", **common)
        elif role is Role.COURIER:
            entity = Courier(online=True, **common)
        else:
            entity = Admin(**common)
        user_id = self._write(lambda: self.app.users.create(entity, entity.password_hash))
        return self.app.users.by_id(user_id)

    def shop(self, owner_id: str):
        from waimai.domain.entities import Shop

        entity = Shop(
            shop_id="",
            name="集成测试小厨",
            owner_id=owner_id,
            address=DEFAULT_ADDRESS,
            open_time="09:00",
            close_time="21:00",
            is_open=True,
            delivery_fee_cents=300,
            packing_fee_cents=100,
        )
        shop_id = self._write(lambda: self.app.shops.create(entity))
        return self.app.shops.by_id(shop_id)

    def dish(self, shop_id: str):
        from waimai.domain.entities import Dish

        entity = Dish(
            dish_id="",
            shop_id=shop_id,
            name="宫保鸡丁",
            price_cents=DISH_PRICE_CENTS,
            category="热菜",
            is_on_sale=True,
        )
        dish_id = self._write(lambda: self.app.dishes.create(entity))
        return self.app.dishes.by_id(dish_id)

    def stock(self, shop_id: str, dish_id: str, quantity: int):
        with self.app.db.transaction():
            self.app.stocks.set_quantity(
                shop_id, dish_id, self.app.clock.now().date(), quantity
            )
        return stock_qty(self.app, shop_id, dish_id)


def stock_qty(app: AppServices, shop_id: str, dish_id: str) -> int:
    """读取「下单当日」库存行的剩余份数（真实 SQLite 行）。"""
    row = app.stocks.get(shop_id, dish_id, app.clock.now().date())
    assert row is not None
    return row.qty


def place_and_pay(world, request_no: str = "REQ-E2E-0001"):
    """公共前置：加购 2 份 → 下单 → 支付，返回待接单订单。"""
    app = world.app
    app.cart.add(world.customer.user_id, world.dish.dish_id, BUY_QTY)
    order = app.order.place_order(world.customer, request_no, DEFAULT_ADDRESS, remark="少放辣")
    paid = app.order.pay(world.customer, order.order_id, PaymentMethod.ALIPAY)
    assert paid.status is OrderStatus.PAID_WAITING_ACCEPT
    return app.orders.must_get(order.order_id)


# ---------------------------------------------------------------------------
# 模块装配证据：被测对象是真实协作对象，不是替身
# ---------------------------------------------------------------------------


def test_services_are_real_collaborators(app: AppServices) -> None:
    """容器装配的 8 个模块都是真实实现；数据库是真实 SQLite（非 mock）。"""
    assert isinstance(app.cart, CartService)
    assert isinstance(app.order, OrderService)
    assert isinstance(app.flow, OrderFlowService)
    assert isinstance(app.dispatch, DispatchService)
    assert isinstance(app.aftersale, AfterSaleService)
    assert isinstance(app.report, ReportService)
    assert isinstance(app.pay, SimulatedPayGateway)
    assert isinstance(app.db, Database)
    # 仓储也全部真实：断言类型即可证明没有替身注入
    assert isinstance(app.orders, OrderRepository)
    assert isinstance(app.logs, LogRepository)
    assert isinstance(app.refunds, RefundRepository)
    assert isinstance(app.deliveries, DeliveryRepository)
    assert isinstance(app.reviews, ReviewRepository)
    # 数据库真实可用（16 张表）：能直接执行 SQL
    assert app.db.scalar("SELECT COUNT(*) FROM orders", default=0) == 0


# ---------------------------------------------------------------------------
# 场景 1：下单 → 支付 → 接单 → 制作 → 抢单 → 送达 → 确认 → 评价 → 报表
# ---------------------------------------------------------------------------


def test_order_lifecycle_end_to_end(world) -> None:
    """一条端到端链路穿越 cart/order/flow/dispatch/aftersale/report 六个服务层模块。"""
    app = world.app
    shop_id, dish_id = world.shop.shop_id, world.dish.dish_id
    assert world.stock_qty() == 10

    # ---- ① 加购 + 下单（cart_service → order_service → repositories）----
    app.cart.add(world.customer.user_id, dish_id, BUY_QTY)
    view = app.cart.view(world.customer.user_id)
    assert view.goods_total_cents == DISH_PRICE_CENTS * BUY_QTY
    order = app.order.place_order(world.customer, "REQ-E2E-0001", DEFAULT_ADDRESS, remark="少放辣")
    assert order.status is OrderStatus.PENDING_PAYMENT
    assert order.payable_cents == EXPECTED_PAYABLE
    assert order.items[0].qty == BUY_QTY
    assert world.stock_qty() == 10 - BUY_QTY          # 下单即扣库存（真实库存行）
    assert app.cart.view(world.customer.user_id).is_empty  # 下单后清空购物车
    order_id = order.order_id
    assert app.db.scalar("SELECT COUNT(*) FROM orders", default=0) == 1

    # ---- ② 支付（order_service → infra.payment → flow_service）----
    paid = app.order.pay(world.customer, order_id, PaymentMethod.ALIPAY)
    assert paid.status is OrderStatus.PAID_WAITING_ACCEPT
    assert paid.payment_method is PaymentMethod.ALIPAY

    # ---- ③ 商家接单 + 制作完成（order_service → flow_service）----
    cooking = app.order.accept(world.merchant_session, order_id)
    assert cooking.status is OrderStatus.ACCEPTED_COOKING
    ready = app.order.mark_manufactured(world.merchant_session, order_id)
    assert ready.status is OrderStatus.READY_TO_DISPATCH
    assert ready.manufactured_at is not None

    # ---- ④ 抢单池 → 抢单 → 送达（dispatch_service → flow_service）----
    pool_ids = [item.order_id for item in app.dispatch.pool(world.courier_session)]
    assert order_id in pool_ids
    grabbing = app.dispatch.grab(world.courier_session, order_id)
    assert grabbing.status is OrderStatus.DISPATCHING
    assert grabbing.courier_id == world.courier.user_id
    delivery = app.deliveries.by_order(order_id)
    assert delivery is not None and delivery.courier_id == world.courier.user_id
    delivered = app.dispatch.deliver(world.courier_session, order_id)
    assert delivered.status is OrderStatus.DELIVERED
    assert delivered.delivered_at is not None

    # ---- ⑤ 顾客确认收货（order_service → flow_service）----
    completed = app.order.confirm_receipt(world.customer, order_id)
    assert completed.status is OrderStatus.COMPLETED
    assert completed.completed_at is not None
    assert world.stock_qty() == 10 - BUY_QTY  # 正常完成不回补库存

    # ---- ⑥ 评价（order_service → repositories，一单一评）----
    review = app.order.review(world.customer, order_id, 5, "分量足，送得快")
    assert review.level == 5
    detail = app.order.detail(world.customer, order_id)
    assert "5 星" in detail.review_note

    # ---- ⑦ 售后模块参与闭环：已完成订单不可再申请退款 ----
    from waimai.domain.errors import BusinessRuleError

    with pytest.raises(BusinessRuleError):
        app.aftersale.request_refund(world.customer, order_id, "太辣了")

    # ---- ⑧ 报表核对（report_service 聚合 catalog/order 写入的真实行）----
    platform = app.report.platform_dashboard(world.admin_session)
    assert platform["gmv_cents"] == EXPECTED_PAYABLE
    assert platform["status_counts"]["已完成"] == 1
    shop_board = app.report.shop_dashboard(world.merchant_session)
    assert shop_board["status_counts"]["已完成"] == 1
    assert shop_board["top_dishes"][0]["quantity"] == BUY_QTY

    # ---- ⑨ 审计日志（flow_service / order_service 写的真实行）----
    actions = [log.action for log in app.logs.timeline(order_id)]
    for expected_action in ("创建订单", "支付成功", "商家接单", "标记制作完成", "顾客确认收货", "评价订单"):
        assert expected_action in actions
    assert len(actions) >= 7

    # ---- ⑩ 数据库原始行复核：SQLite 里确实是一条「已完成」订单 ----
    row = app.db.query_one(
        "SELECT status, payable_cents FROM orders WHERE request_no = ?", ("REQ-E2E-0001",)
    )
    assert row is not None
    assert row["status"] == OrderStatus.COMPLETED.value
    assert int(row["payable_cents"]) == EXPECTED_PAYABLE


# ---------------------------------------------------------------------------
# 场景 2：已支付待接单取消 → 全额退款 + 回补库存（制造前取消，回补）
# ---------------------------------------------------------------------------


def test_cancel_after_payment_restocks_stock(world) -> None:
    """order_service.cancel → flow_service（退款记录 + RESTOCK）→ 库存回补。"""
    app = world.app
    order = place_and_pay(world, "REQ-E2E-0002")
    assert world.stock_qty() == 10 - BUY_QTY

    cancelled = app.order.cancel(world.customer, order.order_id, "临时有事")
    assert cancelled.status is OrderStatus.CANCELLED
    assert world.stock_qty() == 10  # 未标记制作完成 → 回补

    refunds = app.refunds.by_order(order.order_id)
    assert len(refunds) == 1
    assert refunds[0].amount_cents == EXPECTED_PAYABLE
    assert refunds[0].restock is True
    assert refunds[0].refund_type.value == "取消退款"


# ---------------------------------------------------------------------------
# 场景 3：制作完成后退款（不回补库存，直到管理员确认到账）
# ---------------------------------------------------------------------------


def test_refund_after_manufactured_keeps_stock(world) -> None:
    """aftersale_service + flow_service：★回补分界 = 是否标记制作完成。"""
    app = world.app
    order = place_and_pay(world, "REQ-E2E-0003")
    app.order.accept(world.merchant_session, order.order_id)
    app.order.mark_manufactured(world.merchant_session, order.order_id)

    app.aftersale.request_refund(world.customer, order.order_id, "上错菜了")
    refunding = app.aftersale.approve_refund(world.merchant_session, order.order_id, "同意")
    assert refunding.status is OrderStatus.REFUNDING
    assert world.stock_qty() == 10 - BUY_QTY  # 已制作完成 → 不回补

    refunded = app.aftersale.mark_refund_arrived(world.admin_session, order.order_id)
    assert refunded.status is OrderStatus.REFUNDED
    records = app.refunds.by_order(order.order_id)
    assert records[-1].amount_cents == EXPECTED_PAYABLE
    assert records[-1].restock is False
    assert world.stock_qty() == 10 - BUY_QTY


# ---------------------------------------------------------------------------
# 场景 4：幂等下单（跨请求重复提交只产生一张订单）
# ---------------------------------------------------------------------------


def test_repeated_request_no_creates_single_order(world) -> None:
    """order_service 的幂等键 + repositories 唯一约束：重复提交不重复扣库存。"""
    app = world.app
    app.cart.add(world.customer.user_id, world.dish.dish_id, BUY_QTY)
    first = app.order.place_order(world.customer, "REQ-E2E-0004", DEFAULT_ADDRESS)
    second = app.order.place_order(world.customer, "REQ-E2E-0004", DEFAULT_ADDRESS)
    assert second.order_id == first.order_id
    assert app.db.scalar("SELECT COUNT(*) FROM orders", default=0) == 1
    assert world.stock_qty() == 10 - BUY_QTY
