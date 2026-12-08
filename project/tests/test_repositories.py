"""仓储层集成测试：内存 SQLite 上的 16 表建表与各表往返（REQ-024/031）。

重点验证：
* schema 能一次建齐 16 张表，外键/唯一约束生效；
* 用户、店铺、菜品、库存、购物车、订单的写读往返字段不丢；
* ``stocks.deduct`` 的原子扣减：不足时返回 False 且库存不变（防超卖 REQ-009）；
* 定时扫描依赖的两个查询：``list_pending_pay`` / ``list_dispatch_timeout``；
* 写操作必须包在事务里，中途异常整体回滚（REQ-031）。
"""

from __future__ import annotations

import sqlite3
from datetime import timedelta

import pytest

from waimai.data.database import DatabaseError
from waimai.domain.entities import Customer
from waimai.domain.enums import OrderStatus, Role
from waimai.domain.errors import NotFoundError

#: schema.sql 定义的 16 张业务表
EXPECTED_TABLES = {
    "users",
    "shops",
    "dishes",
    "dish_stock",
    "carts",
    "cart_items",
    "orders",
    "order_items",
    "price_change_requests",
    "delivery_records",
    "refund_records",
    "reviews",
    "dispute_records",
    "operation_logs",
    "system_config",
    "idempotency",
}


def test_schema_creates_16_tables(db) -> None:
    """建库脚本一次建齐 16 张业务表。"""
    rows = db.query_all(
        "SELECT name FROM sqlite_master WHERE type = 'table' "
        "AND name NOT LIKE 'sqlite_%'"
    )
    assert {row["name"] for row in rows} == EXPECTED_TABLES


# ---------------------------------------------------------------------------
# 用户
# ---------------------------------------------------------------------------


def test_customer_roundtrip(factory) -> None:
    """顾客：建 → 按手机号/ID 回读，中文姓名与地址不丢。"""
    customer = factory.user(Role.CUSTOMER, phone="13800000001", name="张伟")
    assert customer.user_id.isdigit()

    loaded = factory.users.by_phone("13800000001")
    assert loaded is not None
    assert loaded.user_id == customer.user_id
    assert loaded.name == "张伟"
    assert loaded.role is Role.CUSTOMER
    assert getattr(loaded, "default_address") == "南京市栖霞区仙林大道 163 号"
    assert factory.users.by_id(customer.user_id).phone == "13800000001"


def test_merchant_reads_shop_id_from_join(factory) -> None:
    """商家回读时通过 LEFT JOIN 带出 shop_id（一商家一店）。"""
    merchant = factory.user(Role.MERCHANT, phone="13800000002")
    shop = factory.shop(merchant.user_id)
    loaded = factory.users.by_id(merchant.user_id)
    assert loaded is not None
    assert loaded.shop_id == shop.shop_id
    assert factory.shops.by_owner(merchant.user_id).shop_id == shop.shop_id


def test_courier_online_and_active_order_count(factory) -> None:
    """配送员在线状态可改；在途单数按非终态订单统计（REQ-012）。"""
    merchant = factory.user(Role.MERCHANT)
    customer = factory.user(Role.CUSTOMER)
    courier = factory.user(Role.COURIER)
    shop = factory.shop(merchant.user_id)

    assert courier.online is True
    with factory.db.transaction():
        factory.users.set_online(courier.user_id, False)
    assert factory.users.by_id(courier.user_id).online is False

    order = factory.order(
        customer.user_id,
        shop.shop_id,
        status=OrderStatus.PAID_WAITING_ACCEPT,
        courier_id=courier.user_id,
    )
    factory.save_order(order)
    reloaded = factory.users.by_id(courier.user_id)
    assert reloaded.active_order_count == 1


def test_user_password_and_active_flags(factory, db) -> None:
    """改密同时更新首登强制改密标记；禁用账号后 is_active=False（REQ-001/002）。"""
    user = factory.user(Role.CUSTOMER, phone="13800000003")
    with db.transaction():
        factory.users.update_password(user.user_id, "new-hash", must_change=True)
    loaded = factory.users.by_id(user.user_id)
    assert loaded.password_hash == "new-hash"
    assert loaded.must_change_password is True

    with db.transaction():
        factory.users.set_active(user.user_id, False)
    assert factory.users.by_id(user.user_id).is_active is False


def test_duplicate_phone_rejected(factory, db) -> None:
    """登录账号唯一（REQ-024）：重复手机号触发 UNIQUE 约束。"""
    factory.user(Role.CUSTOMER, phone="13800000004")
    duplicate = Customer(
        user_id="",
        phone="13800000004",
        name="重复账号",
        password_hash="hash",
    )
    with pytest.raises(sqlite3.IntegrityError):
        with db.transaction():
            factory.users.create(duplicate, "hash")
    assert factory.users.by_phone("13800000004") is not None


# ---------------------------------------------------------------------------
# 店铺 / 菜品 / 库存
# ---------------------------------------------------------------------------


def test_shop_roundtrip_and_search(factory) -> None:
    merchant = factory.user(Role.MERCHANT)
    shop = factory.shop(merchant.user_id, name="仙林小厨", address="仙林大道 163 号")

    loaded = factory.shops.by_id(shop.shop_id)
    assert loaded.name == "仙林小厨"
    assert loaded.open_time == "09:00" and loaded.close_time == "21:00"
    assert loaded.is_open is True
    assert factory.shops.by_owner(merchant.user_id).shop_id == shop.shop_id
    assert [s.shop_id for s in factory.shops.search("仙林")] == [shop.shop_id]
    assert factory.shops.search("不存在的店") == []


def test_dish_roundtrip_filters_and_updates(factory) -> None:
    merchant = factory.user(Role.MERCHANT)
    shop = factory.shop(merchant.user_id)
    dish = factory.dish(shop.shop_id, name="宫保鸡丁", price_cents=2500)
    other = factory.dish(shop.shop_id, name="牛肉面", price_cents=1800, category="主食")

    loaded = factory.dishes.by_id(dish.dish_id)
    assert loaded.price_cents == 2500
    # list_by_shop 按 (category, id) 排序：主食「牛肉面」在前，热菜「宫保鸡丁」在后
    assert [d.name for d in factory.dishes.list_by_shop(shop.shop_id)] == [
        "牛肉面",
        "宫保鸡丁",
    ]
    assert [d.name for d in factory.dishes.list_by_shop(
        shop.shop_id, include_off_sale=False
    )] == ["牛肉面", "宫保鸡丁"]
    assert factory.dishes.categories(shop.shop_id) == ["主食", "热菜"]

    # 改价 + 下架 + 销量
    with factory.db.transaction():
        dish.change_price(3000)
        dish.take_off_sale()
        factory.dishes.update(dish)
        factory.dishes.add_sales(dish.dish_id, 3)
    changed = factory.dishes.by_id(dish.dish_id)
    assert changed.price_cents == 3000
    assert changed.is_on_sale is False
    assert changed.sales_count == 3
    assert [d.dish_id for d in factory.dishes.list_by_shop(
        shop.shop_id, include_off_sale=False
    )] == [other.dish_id]

    with factory.db.transaction():
        factory.dishes.delete(other.dish_id)
    assert factory.dishes.by_id(other.dish_id) is None


def test_stock_roundtrip_and_atomic_deduct(factory, db) -> None:
    """扣减成功一次后归零；再扣不足返回 False 且库存不变（REQ-009）。"""
    merchant = factory.user(Role.MERCHANT)
    shop = factory.shop(merchant.user_id)
    dish = factory.dish(shop.shop_id)
    stock = factory.stock(shop.shop_id, dish.dish_id, quantity=5)
    on = stock.stock_date

    with db.transaction():
        assert factory.stocks.deduct(shop.shop_id, dish.dish_id, on, 5) is True
    assert factory.stocks.get(shop.shop_id, dish.dish_id, on).qty == 0

    with db.transaction():
        assert factory.stocks.deduct(shop.shop_id, dish.dish_id, on, 1) is False
    assert factory.stocks.get(shop.shop_id, dish.dish_id, on).qty == 0

    with db.transaction():
        factory.stocks.replenish(shop.shop_id, dish.dish_id, on, 2)
    assert factory.stocks.get(shop.shop_id, dish.dish_id, on).qty == 2
    assert factory.stocks.list_for_shop(shop.shop_id, on)[dish.dish_id].qty == 2


# ---------------------------------------------------------------------------
# 购物车
# ---------------------------------------------------------------------------


def test_cart_roundtrip(factory, db) -> None:
    customer = factory.user(Role.CUSTOMER)
    merchant = factory.user(Role.MERCHANT)
    shop = factory.shop(merchant.user_id)
    dish = factory.dish(shop.shop_id, price_cents=2500)

    empty = factory.carts.load(customer.user_id)
    assert empty.items == [] and empty.shop_id == ""

    with db.transaction():
        factory.carts.add_item(customer.user_id, dish.dish_id, 2)
    with db.transaction():
        factory.carts.add_item(customer.user_id, dish.dish_id, 1)
    loaded = factory.carts.load(customer.user_id)
    assert loaded.shop_id == shop.shop_id
    assert [(item.dish_id, item.qty) for item in loaded.items] == [(dish.dish_id, 3)]
    assert loaded.items[0].dish_name == "宫保鸡丁"
    assert loaded.items[0].unit_price_cents == 2500

    with db.transaction():
        factory.carts.set_quantity(customer.user_id, dish.dish_id, 5)
    assert factory.carts.load(customer.user_id).items[0].qty == 5

    with db.transaction():
        factory.carts.set_quantity(customer.user_id, dish.dish_id, 0)
    assert factory.carts.load(customer.user_id).items == []

    with db.transaction():
        factory.carts.add_item(customer.user_id, dish.dish_id, 1)
        factory.carts.clear(customer.user_id)
    assert factory.carts.load(customer.user_id).items == []


# ---------------------------------------------------------------------------
# 订单
# ---------------------------------------------------------------------------


def test_order_roundtrip_preserves_price_snapshot(factory) -> None:
    """订单与明细往返：价格快照、费用、收货地址全部原样（REQ-008）。"""
    merchant = factory.user(Role.MERCHANT)
    customer = factory.user(Role.CUSTOMER)
    shop = factory.shop(merchant.user_id)
    dish = factory.dish(shop.shop_id, name="宫保鸡丁", price_cents=1800)
    rice = factory.dish(shop.shop_id, name="米饭", price_cents=200, category="主食")

    order = factory.order(
        customer.user_id,
        shop.shop_id,
        items=[(dish, 2), (rice, 1)],
    )
    saved = factory.save_order(order)
    loaded = factory.orders.by_id(saved.order_id)

    assert loaded is not None
    assert loaded.order_id == order.order_id
    assert loaded.request_no == order.request_no
    assert loaded.status is OrderStatus.PENDING_PAYMENT
    assert loaded.goods_total_cents == 3800
    assert loaded.payable_cents == 4200
    assert loaded.delivery_address == "南京市栖霞区仙林大道 163 号"
    assert loaded.shop_name_snapshot == "仙林小厨"
    assert [(item.dish_name_snapshot, item.unit_price_cents_snapshot, item.qty)
            for item in loaded.items] == [("宫保鸡丁", 1800, 2), ("米饭", 200, 1)]
    assert factory.orders.by_request_no(order.request_no).order_id == order.order_id


def test_order_must_get_missing_raises(factory) -> None:
    with pytest.raises(NotFoundError, match="订单不存在"):
        factory.orders.must_get("OD-NOT-EXIST")


def test_order_save_after_transition(factory, db) -> None:
    """状态迁移后 save：状态与支付时间一起落库。"""
    merchant = factory.user(Role.MERCHANT)
    customer = factory.user(Role.CUSTOMER)
    shop = factory.shop(merchant.user_id)
    order = factory.save_order(factory.order(customer.user_id, shop.shop_id))

    order.status = OrderStatus.PAID_WAITING_ACCEPT
    order.paid_at = factory.clock.now()
    with db.transaction():
        factory.orders.save(order)

    loaded = factory.orders.by_id(order.order_id)
    assert loaded.status is OrderStatus.PAID_WAITING_ACCEPT
    assert loaded.paid_at is not None


def test_order_lists_and_status_filter(factory) -> None:
    merchant = factory.user(Role.MERCHANT)
    customer = factory.user(Role.CUSTOMER)
    other_customer = factory.user(Role.CUSTOMER)
    shop = factory.shop(merchant.user_id)
    pending = factory.save_order(
        factory.order(customer.user_id, shop.shop_id)
    )
    paid = factory.save_order(
        factory.order(
            customer.user_id,
            shop.shop_id,
            status=OrderStatus.PAID_WAITING_ACCEPT,
        )
    )
    foreign = factory.save_order(
        factory.order(other_customer.user_id, shop.shop_id)
    )

    mine = factory.orders.list_for_customer(customer.user_id)
    assert {o.order_id for o in mine} == {pending.order_id, paid.order_id}
    assert [o.order_id for o in factory.orders.list_for_customer(
        customer.user_id, statuses=[OrderStatus.PENDING_PAYMENT]
    )] == [pending.order_id]
    assert foreign.order_id not in {o.order_id for o in mine}

    shop_orders = factory.orders.list_for_shop(shop.shop_id)
    assert {o.order_id for o in shop_orders} == {
        pending.order_id,
        paid.order_id,
        foreign.order_id,
    }
    assert factory.orders.count_by_status() == {"待支付": 2, "已支付待接单": 1}


def test_list_pending_pay_respects_deadline(factory, clock) -> None:
    """待支付超时扫描：只返回已过支付时限的订单。"""
    merchant = factory.user(Role.MERCHANT)
    customer = factory.user(Role.CUSTOMER)
    shop = factory.shop(merchant.user_id)
    order = factory.save_order(factory.order(customer.user_id, shop.shop_id))

    assert factory.orders.list_pending_pay(clock.now()) == []
    later = clock.now() + timedelta(minutes=16)
    assert [o.order_id for o in factory.orders.list_pending_pay(later)] == [
        order.order_id
    ]


def test_list_dispatch_timeout_and_notified(factory, clock, db) -> None:
    """15 分钟未接单扫描：只看待配送、无骑手、未提醒过的订单（REQ-013）。"""
    merchant = factory.user(Role.MERCHANT)
    customer = factory.user(Role.CUSTOMER)
    shop = factory.shop(merchant.user_id)
    ready_at = clock.now()
    order = factory.order(
        customer.user_id,
        shop.shop_id,
        status=OrderStatus.READY_TO_DISPATCH,
        manufactured_at=ready_at,
        dispatch_ready_at=ready_at,
    )
    factory.save_order(order)

    deadline = ready_at + timedelta(minutes=15)
    assert [o.order_id for o in factory.orders.list_dispatch_timeout(deadline)] == [
        order.order_id
    ]

    with db.transaction():
        factory.orders.mark_dispatch_notified(order.order_id, deadline)
    assert factory.orders.list_dispatch_timeout(deadline) == []


# ---------------------------------------------------------------------------
# 事务（REQ-031）
# ---------------------------------------------------------------------------


def test_transaction_rollback_leaves_no_partial_data(db, factory) -> None:
    """外层事务中途失败：内层已写入的用户也必须整体回滚（无半完成）。"""
    with pytest.raises(RuntimeError, match="模拟建单中途失败"):
        with db.transaction():
            factory.user(Role.CUSTOMER, phone="13700000001")
            raise RuntimeError("模拟建单中途失败")
    assert factory.users.by_phone("13700000001") is None


def test_write_outside_transaction_rejected(db, factory) -> None:
    """仓储写方法脱离事务调用会被数据库层拒绝，防止自动提交破坏原子性。"""
    customer = Customer(
        user_id="",
        phone="13800000005",
        name="未提交用户",
        password_hash="hash",
    )
    with pytest.raises(DatabaseError, match="transaction"):
        factory.users.create(customer, "hash")


def test_duplicate_request_no_rejected(factory, db) -> None:
    """幂等请求号唯一（REQ-021）：同一 request_no 第二次建单被唯一约束挡住。"""
    merchant = factory.user(Role.MERCHANT)
    customer = factory.user(Role.CUSTOMER)
    shop = factory.shop(merchant.user_id)
    first = factory.order(customer.user_id, shop.shop_id, request_no="REQ-FIXED")
    factory.save_order(first)
    second = factory.order(customer.user_id, shop.shop_id, request_no="REQ-FIXED")
    with pytest.raises(sqlite3.IntegrityError):
        factory.save_order(second)
    assert factory.orders.by_request_no("REQ-FIXED").order_id == first.order_id
