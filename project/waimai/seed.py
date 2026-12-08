"""演示数据种子：首次运行时写入账号、店铺、菜品、库存与几种状态的订单。

设计目标（对应实验报告「运行结果」一章）：

* 四个角色都能登录并看到有内容的工作台；
* 顾客「我的订单」里有 7 种典型状态：待支付、已支付待接单、已接单制作中、
  待配送、配送中、已送达、已完成，方便逐屏截图与状态机演示；
* 所有数据均通过**服务层**写入，保证与手工操作完全同源（不绕过权限与状态机）。
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from .data.database import Database
from .domain.entities import Admin, DeliveryRecord, Shop
from .domain.enums import OrderEvent, PaymentMethod, Role
from .domain.errors import WaimaiError
from .infra.ids import new_delivery_id, new_request_no
from .infra.security import hash_password
if TYPE_CHECKING:
    from .services.container import AppServices

DEMO_PASSWORD = "Passw0rd"

ADMIN_PHONE = "13900000000"
MERCHANT1_PHONE = "13800000001"
MERCHANT2_PHONE = "13800000002"
COURIER1_PHONE = "13700000001"
COURIER2_PHONE = "13700000002"
CUSTOMER1_PHONE = "13600000001"
CUSTOMER2_PHONE = "13600000002"

SHOP1_NAME = "川味小厨"
SHOP2_NAME = "轻食沙拉铺"
SHOP1_ADDRESS = "南京市栖霞区仙林大道 163 号 1 栋 12 号铺"
SHOP2_ADDRESS = "南京市栖霞区学则路 9 号 A 座 101"
CUSTOMER1_ADDRESS = "南京市栖霞区仙林大道 163 号 3 栋 502"

MENU_SHOP1 = (
    ("宫保鸡丁", 2800, "热菜", "鸡腿肉、花生米、干辣椒，微辣下饭"),
    ("麻婆豆腐", 1800, "热菜", "嫩豆腐配牛肉末，麻辣鲜香"),
    ("回锅肉", 3200, "热菜", "二刀肉配蒜苗，肥而不腻"),
    ("酸辣汤", 1200, "汤品", "酸辣开胃，配米饭更佳"),
    ("米饭", 200, "主食", "东北珍珠米"),
    ("冰可乐", 400, "饮品", "330ml 罐装"),
)
MENU_SHOP2 = (
    ("鸡胸沙拉", 2600, "轻食", "低温慢煮鸡胸、藜麦、时蔬"),
    ("牛油果能量碗", 3200, "轻食", "牛油果、鹰嘴豆、糙米、温泉蛋"),
    ("全麦三明治", 1800, "主食", "全麦面包配火腿芝士"),
    ("鲜榨橙汁", 1200, "饮品", "当日鲜榨，不加水不加糖"),
)


def seed_demo(services: AppServices) -> bool:
    """写入演示数据；已有完整演示数据返回 ``False``，本次写入返回 ``True``。

    若上次播种中途失败（有账号但没有订单），先清空半成品再重播，避免演示库永久残缺。
    """
    if services.users.by_phone(ADMIN_PHONE) is not None:
        if sum(services.orders.count_by_status().values()) > 0:
            return False
        _reset_demo(services)
    try:
        _SeedRun(services).run()
    except Exception as exc:  # pylint: disable=broad-exception-caught
        # 播种失败要清场，否则下次启动会因「管理员已存在」直接跳过，演示库永久残缺
        _reset_demo(services)
        raise WaimaiError(f"演示数据写入失败：{exc}") from exc
    return True


#: 清空演示库时的删除顺序（子表在前，满足外键约束）
_DEMO_TABLES = (
    "idempotency",
    "operation_logs",
    "refund_records",
    "delivery_records",
    "price_change_requests",
    "order_items",
    "orders",
    "cart_items",
    "carts",
    "reviews",
    "dispute_records",
    "dish_stock",
    "dishes",
    "shops",
    "users",
)


def _reset_demo(services: AppServices) -> None:
    """清空演示库的所有业务数据（保留 system_config 参数）。"""
    with services.db.transaction():
        for table in _DEMO_TABLES:
            services.db.execute(f"DELETE FROM {table}")


class _SeedRun:  # pylint: disable=too-few-public-methods,too-many-instance-attributes
    """一次性的种子写入流程（拆成方法便于阅读）。"""

    def __init__(self, services: AppServices) -> None:
        self.services = services
        self.db: Database = services.db
        self.menus: dict[str, list[str]] = {}

    # ---- 主流程 ----

    def run(self) -> None:
        """按依赖顺序写入所有演示数据。"""
        services = self.services
        self._create_admin()
        admin = services.auth.login(ADMIN_PHONE, DEMO_PASSWORD)
        shop1 = self._create_merchant(admin, MERCHANT1_PHONE, "王老板", SHOP1_NAME,
                                      SHOP1_ADDRESS)
        shop2 = self._create_merchant(admin, MERCHANT2_PHONE, "李店长", SHOP2_NAME,
                                      SHOP2_ADDRESS)
        self._create_courier(admin, COURIER1_PHONE, "骑手小赵")
        self._create_courier(admin, COURIER2_PHONE, "骑手小钱")

        merchant1 = services.auth.login(MERCHANT1_PHONE, DEMO_PASSWORD)
        self.menus[shop1.shop_id] = self._add_menu(merchant1, MENU_SHOP1)
        merchant2 = services.auth.login(MERCHANT2_PHONE, DEMO_PASSWORD)
        self.menus[shop2.shop_id] = self._add_menu(merchant2, MENU_SHOP2)

        customer1 = services.auth.register_customer(
            CUSTOMER1_PHONE, DEMO_PASSWORD, "林小满", CUSTOMER1_ADDRESS
        )
        services.auth.register_customer(
            CUSTOMER2_PHONE, DEMO_PASSWORD, "周一鸣", "南京市栖霞区文苑路 1 号 6 栋 301"
        )

        order_ids = self._create_orders(customer1.user_id, shop1, shop2,
                                        merchant1, merchant2)
        self._log(f"演示数据完成：{len(order_ids)} 笔订单，账号密码统一 {DEMO_PASSWORD}")

    # ---- 账号与店铺 ----

    def _create_admin(self) -> None:
        admin = Admin(
            user_id="",
            phone=ADMIN_PHONE,
            name="平台管理员",
            password_hash=hash_password(DEMO_PASSWORD),
        )
        with self.db.transaction():
            self.services.users.create(admin, admin.password_hash)

    def _create_merchant(self, admin, phone: str, name: str, shop_name: str,
                         address: str) -> Shop:
        services = self.services
        user = services.auth.create_staff(admin, Role.MERCHANT, phone, name, DEMO_PASSWORD)
        shop = Shop(
            shop_id="",
            name=shop_name,
            owner_id=user.user_id,
            address=address,
            description=f"{shop_name}的演示店铺",
            open_time="00:00",
            close_time="23:59",
            delivery_fee_cents=300,
            packing_fee_cents=100,
        )
        with self.db.transaction():
            services.shops.create(shop)
        created = services.shops.by_owner(user.user_id)
        if created is None:  # pragma: no cover - 刚写入
            raise WaimaiError("店铺创建失败")
        return created

    def _create_courier(self, admin, phone: str, name: str) -> None:
        self.services.auth.create_staff(admin, Role.COURIER, phone, name, DEMO_PASSWORD)

    def _add_menu(self, merchant, menu: tuple[tuple[str, int, str, str], ...]) -> list[str]:
        dish_ids: list[str] = []
        for name, price_cents, category, description in menu:
            dish = self.services.catalog.create_dish(
                merchant, name, price_cents, category, description
            )
            self.services.catalog.set_stock(merchant, dish.dish_id, 60)
            dish_ids.append(dish.dish_id)
        return dish_ids

    # ---- 订单 ----

    def _create_orders(self, customer_id: str, shop1: Shop, shop2: Shop,
                       merchant1, merchant2) -> list[str]:
        services = self.services
        courier = services.auth.login(COURIER1_PHONE, DEMO_PASSWORD)
        order_ids: list[str] = []
        menu1 = self.menus[shop1.shop_id]
        menu2 = self.menus[shop2.shop_id]

        # 1) 已支付待接单：商家工作台「待处理」列表
        order_ids.append(self._place_and_pay(
            customer_id, shop1.shop_id, [(menu1[0], 1), (menu1[1], 2)],
            "少放辣，谢谢"))
        # 2) 已接单制作中
        cooking = self._place_and_pay(customer_id, shop1.shop_id, [(menu1[0], 2)],
                                      "多放花生米")
        services.order.accept(merchant1, cooking)
        order_ids.append(cooking)
        # 3) 待配送：商家已标记制作完成，骑手抢单池可见
        ready = self._place_and_pay(customer_id, shop2.shop_id, [(menu2[0], 1)], "")
        services.order.accept(merchant2, ready)
        services.order.mark_manufactured(merchant2, ready)
        order_ids.append(ready)
        # 4) 配送中
        delivering = self._place_and_pay(customer_id, shop1.shop_id, [(menu1[1], 1)], "")
        services.order.accept(merchant1, delivering)
        services.order.mark_manufactured(merchant1, delivering)
        self._start_delivery(delivering, courier)
        order_ids.append(delivering)
        # 5) 已送达：等待自动完成
        delivered = self._place_and_pay(customer_id, shop2.shop_id, [(menu2[1], 1)],
                                        "放门口即可")
        services.order.accept(merchant2, delivered)
        services.order.mark_manufactured(merchant2, delivered)
        self._start_delivery(delivered, courier)
        self._deliver(delivered, courier)
        order_ids.append(delivered)
        # 6) 已完成：顾客确认收货（可评价）
        completed = self._place_and_pay(
            customer_id, shop1.shop_id, [(menu1[0], 1), (menu1[3], 1)], "不要香菜")
        services.order.accept(merchant1, completed)
        services.order.mark_manufactured(merchant1, completed)
        self._start_delivery(completed, courier)
        self._deliver(completed, courier)
        customer = services.auth.login(CUSTOMER1_PHONE, DEMO_PASSWORD)
        services.order.confirm_receipt(customer, completed)
        order_ids.append(completed)
        # 7) 待支付：收银台演示（15 分钟内不支付会被调度器取消）
        order_ids.append(self._place_only(customer_id, shop2.shop_id, [(menu2[2], 1)],
                                          "加一杯橙汁"))
        services.auth.login(MERCHANT1_PHONE, DEMO_PASSWORD)
        return order_ids

    def _place_only(self, customer_id: str, shop_id: str, items: list[tuple[str, int]],
                    remark: str) -> str:
        """加购 + 下单（不支付），返回订单号。"""
        services = self.services
        for dish_id, quantity in items:
            services.cart.add(customer_id, dish_id, quantity)
        customer = services.auth.login(CUSTOMER1_PHONE, DEMO_PASSWORD)
        order = services.order.place_order(
            customer, new_request_no(services.clock.now()), CUSTOMER1_ADDRESS, remark
        )
        if order.shop_id != shop_id:  # pragma: no cover - 由购物车校验保证
            raise WaimaiError(f"种子订单店铺不匹配：{order.shop_id} != {shop_id}")
        return order.order_id

    def _place_and_pay(self, customer_id: str, shop_id: str, items: list[tuple[str, int]],
                       remark: str) -> str:
        """下单 + 支付，返回订单号。"""
        order_id = self._place_only(customer_id, shop_id, items, remark)
        customer = self.services.auth.current_session()
        order = self.services.order.pay(customer, order_id, PaymentMethod.ALIPAY)
        if order.status.value != "已支付待接单":  # pragma: no cover - 状态机保证
            raise WaimaiError(f"种子订单支付后状态异常：{order.status.value}")
        return order_id

    def _start_delivery(self, order_id: str, courier) -> None:
        """模拟骑手抢单：写 courier_id + 配送记录，再走 START_DELIVERY 迁移。"""
        services = self.services
        moment = services.clock.now()
        order = services.orders.must_get(order_id)
        order.courier_id = courier.user_id
        record = DeliveryRecord(
            delivery_id=new_delivery_id(moment),
            order_id=order_id,
            courier_id=courier.user_id,
            assign_type="抢单",
        )
        with self.db.transaction():
            services.orders.save(order)
            services.deliveries.create(record, "待取餐")
        services.flow.transition(order_id, OrderEvent.START_DELIVERY, courier, "骑手取餐")
        saved = services.deliveries.by_order(order_id)
        if saved is not None:
            saved.mark_picked_up(moment)
            with self.db.transaction():
                services.deliveries.update(saved, "配送中")

    def _deliver(self, order_id: str, courier) -> None:
        """模拟骑手点击送达：迁移状态并补齐配送记录时间点。"""
        services = self.services
        moment = services.clock.now()
        services.flow.transition(order_id, OrderEvent.DELIVERED, courier, "已送达")
        record = services.deliveries.by_order(order_id)
        if record is not None:
            record.mark_delivered(moment)
            with self.db.transaction():
                services.deliveries.update(record, "已送达")

    def _log(self, message: str) -> None:
        """种子脚本的运行提示（只在命令行可见）。"""
        print(f"[seed] {message}")
