"""仓储层：把 SQL 关在这一层里，上层的服务只看到实体与仓储方法。

分工约定（实验二组件图的「数据访问」）：

* **只做存取与查询**，不做业务判断；状态迁移、库存回补规则、幂等判定都在服务/领域层。
* 写方法**必须**在 :meth:`Database.transaction` 内被调用（``db.execute`` 会强制检查），
  这样「下单 = 扣库存 + 建订单 + 写日志」才能原子提交。
* 订单相关的读取统一 JOIN ``shops`` 取店名快照、LEFT JOIN 退款表取退款到账时间，
  实体映射交给 :mod:`waimai.data.mappers`。
* 实体 ID 是字符串（订单是 ``order_no``），数据库主键是整数，两者转换只在本模块内发生。
"""

from __future__ import annotations

import sqlite3
from collections.abc import Iterable
from datetime import date, datetime
from typing import Any

from waimai.data import mappers
from waimai.data.database import Database
from waimai.domain.entities import (
    Cart,
    DeliveryRecord,
    Dish,
    DishStock,
    DisputeRecord,
    OperationLog,
    Order,
    OrderItem,
    PriceChangeRequest,
    RefundRecord,
    Review,
    Shop,
    SystemConfig,
    User,
)
from waimai.domain.enums import OrderStatus, Role
from waimai.domain.errors import NotFoundError

#: 活跃状态（非终态），用于「在途单数」「配送员任务」等查询
ACTIVE_STATUSES: tuple[str, ...] = tuple(
    status.value for status in OrderStatus if not status.is_final
)


def _placeholders(count: int) -> str:
    """生成 ``?,?,?`` 占位符串（用于 IN 查询）。"""
    return ",".join("?" * count)


def _insert(db: Database, table: str, columns: dict[str, Any]) -> int:
    """按列名字典插入一行，返回自增主键。"""
    names = ", ".join(columns)
    marks = ", ".join(f":{name}" for name in columns)
    sql = f"INSERT INTO {table} ({names}) VALUES ({marks})"
    return db.insert(sql, columns)


def _update(db: Database, table: str, columns: dict[str, Any], key: str,
            key_value: Any) -> int:
    """按主键更新一行，返回受影响行数。"""
    assignments = ", ".join(f"{name} = :{name}" for name in columns)
    sql = f"UPDATE {table} SET {assignments} WHERE {key} = :__key"
    params = dict(columns)
    params["__key"] = key_value
    return db.execute(sql, params)


class UserRepository:
    """users 表：登录、账号管理、配送员在线状态。"""

    #: LEFT JOIN shops 让商家实体能带上 shop_id
    _SELECT = (
        "SELECT u.*, s.id AS shop_id FROM users u "
        "LEFT JOIN shops s ON s.owner_id = u.id"
    )

    def __init__(self, db: Database) -> None:
        self._db = db

    def _from_row(self, row: sqlite3.Row | None) -> User | None:
        if row is None:
            return None
        active = self.count_active_orders(row["id"])
        return mappers.user_from_row(row, shop_id=mappers.entity_id(row["shop_id"]),
                                     active_order_count=active)

    def by_phone(self, phone: str) -> User | None:
        """按手机号查用户（登录用）。"""
        row = self._db.query_one(f"{self._SELECT} WHERE u.phone = ?", (phone,))
        return self._from_row(row)

    def by_id(self, user_id: str) -> User | None:
        """按实体 ID 查用户。"""
        row = self._db.query_one(f"{self._SELECT} WHERE u.id = ?",
                                 (mappers.to_pk(user_id),))
        return self._from_row(row)

    def list_users(self, role: Role | None = None) -> list[User]:
        """列出用户，可按角色过滤（管理端账号管理页）。"""
        sql = self._SELECT
        params: list[Any] = []
        if role is not None:
            sql += " WHERE u.role = ?"
            params.append(role.value)
        sql += " ORDER BY u.role, u.id"
        return [user for row in self._db.query_all(sql, params)
                if (user := self._from_row(row)) is not None]

    def create(self, user: User, password_hash: str) -> str:
        """新建用户，返回实体 ID。"""
        columns = mappers.user_columns(user, password_hash)
        new_pk = _insert(self._db, "users", columns)
        return mappers.entity_id(new_pk)

    def update_password(self, user_id: str, password_hash: str,
                        must_change: bool) -> None:
        """改密并更新「首登强制改密」标记（REQ-001）。"""
        _update(self._db, "users", {
            "password_hash": password_hash,
            "must_change_password": mappers.to_bool_int(must_change),
            "updated_at": mappers.to_iso(datetime.now()),
        }, "id", mappers.to_pk(user_id))

    def set_active(self, user_id: str, is_active: bool) -> None:
        """启用/禁用账号（REQ-030）。"""
        _update(self._db, "users", {
            "is_active": mappers.to_bool_int(is_active),
            "updated_at": mappers.to_iso(datetime.now()),
        }, "id", mappers.to_pk(user_id))

    def set_online(self, user_id: str, online: bool) -> None:
        """配送员上线/下线（REQ-012）。"""
        _update(self._db, "users", {
            "online": mappers.to_bool_int(online),
            "updated_at": mappers.to_iso(datetime.now()),
        }, "id", mappers.to_pk(user_id))

    def record_login(self, user_id: str, moment: datetime) -> None:
        """记录最近登录时间。"""
        _update(self._db, "users", {
            "last_login_at": mappers.to_iso(moment),
            "updated_at": mappers.to_iso(moment),
        }, "id", mappers.to_pk(user_id))

    def update_default_address(self, user_id: str, address: str) -> None:
        """更新顾客默认收货地址（REQ-007）。"""
        _update(self._db, "users", {
            "default_address": address,
            "updated_at": mappers.to_iso(datetime.now()),
        }, "id", mappers.to_pk(user_id))

    def count_active_orders(self, courier_pk: int | None) -> int:
        """配送员当前在途单数（非终态订单）。"""
        if courier_pk is None:
            return 0
        sql = ("SELECT COUNT(*) FROM orders WHERE courier_id = ? "
               f"AND status IN ({_placeholders(len(ACTIVE_STATUSES))})")
        return int(self._db.scalar(sql, (courier_pk, *ACTIVE_STATUSES), default=0))

    def shop_id_for_owner(self, owner_id: str) -> str:
        """商家的店铺 ID；没有店铺返回空串。"""
        value = self._db.scalar("SELECT id FROM shops WHERE owner_id = ?",
                                (mappers.to_pk(owner_id),))
        return mappers.entity_id(value)


class ShopRepository:
    """shops 表：店铺信息与营业状态。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    def by_id(self, shop_id: str) -> Shop | None:
        """按 ID 查店铺。"""
        row = self._db.query_one("SELECT * FROM shops WHERE id = ?",
                                 (mappers.to_pk(shop_id),))
        return mappers.shop_from_row(row) if row else None

    def by_owner(self, owner_id: str) -> Shop | None:
        """查某商家的店铺（一商家一店）。"""
        row = self._db.query_one("SELECT * FROM shops WHERE owner_id = ?",
                                 (mappers.to_pk(owner_id),))
        return mappers.shop_from_row(row) if row else None

    def list_all(self) -> list[Shop]:
        """全部店铺（顾客端店铺列表）。"""
        rows = self._db.query_all("SELECT * FROM shops ORDER BY id")
        return [mappers.shop_from_row(row) for row in rows]

    def search(self, keyword: str = "") -> list[Shop]:
        """按店名/地址模糊搜索（REQ-006 的店铺维度筛选）。"""
        pattern = f"%{keyword.strip()}%"
        rows = self._db.query_all(
            "SELECT * FROM shops WHERE name LIKE ? OR address LIKE ? ORDER BY id",
            (pattern, pattern),
        )
        return [mappers.shop_from_row(row) for row in rows]

    def create(self, shop: Shop) -> str:
        """新建店铺，返回实体 ID。"""
        columns = mappers.shop_columns(shop)
        columns["owner_id"] = mappers.to_pk(shop.owner_id)
        new_pk = _insert(self._db, "shops", columns)
        return mappers.entity_id(new_pk)

    def update(self, shop: Shop) -> None:
        """更新店铺资料与营业状态（REQ-003/025）。"""
        columns = mappers.shop_columns(shop)
        columns["updated_at"] = mappers.to_iso(datetime.now())
        _update(self._db, "shops", columns, "id", mappers.to_pk(shop.shop_id))


class DishRepository:
    """dishes 表：菜品增删改查、上下架、改价、销量。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    def by_id(self, dish_id: str) -> Dish | None:
        """按 ID 查菜品。"""
        row = self._db.query_one("SELECT * FROM dishes WHERE id = ?",
                                 (mappers.to_pk(dish_id),))
        return mappers.dish_from_row(row) if row else None

    def list_by_shop(self, shop_id: str, include_off_sale: bool = True,
                     keyword: str = "", category: str = "") -> list[Dish]:
        """某店铺的菜品列表，可按关键字/分类筛选（REQ-006）。"""
        conditions = ["shop_id = ?"]
        params: list[Any] = [mappers.to_pk(shop_id)]
        if not include_off_sale:
            conditions.append("is_available = 1")
        if keyword.strip():
            conditions.append("name LIKE ?")
            params.append(f"%{keyword.strip()}%")
        if category:
            conditions.append("category = ?")
            params.append(category)
        sql = f"SELECT * FROM dishes WHERE {' AND '.join(conditions)} ORDER BY category, id"
        return [mappers.dish_from_row(row) for row in self._db.query_all(sql, params)]

    def categories(self, shop_id: str) -> list[str]:
        """某店铺出现过的菜品分类（顾客端分类筛选）。"""
        rows = self._db.query_all(
            "SELECT DISTINCT category FROM dishes WHERE shop_id = ? ORDER BY category",
            (mappers.to_pk(shop_id),),
        )
        return [row["category"] for row in rows]

    def create(self, dish: Dish) -> str:
        """新建菜品，返回实体 ID。"""
        new_pk = _insert(self._db, "dishes", mappers.dish_columns(dish))
        return mappers.entity_id(new_pk)

    def update(self, dish: Dish) -> None:
        """更新菜品（含价格、上下架、分类说明）。"""
        columns = mappers.dish_columns(dish)
        columns["updated_at"] = mappers.to_iso(datetime.now())
        _update(self._db, "dishes", columns, "id", mappers.to_pk(dish.dish_id))

    def add_sales(self, dish_id: str, quantity: int) -> None:
        """累加销量（下单时调用，供销量排序）。"""
        self._db.execute(
            "UPDATE dishes SET sales_count = sales_count + ?, updated_at = ? WHERE id = ?",
            (quantity, mappers.to_iso(datetime.now()), mappers.to_pk(dish_id)),
        )

    def delete(self, dish_id: str) -> None:
        """真正删除菜品；历史订单明细已有快照，外键会置空引用。"""
        self._db.execute("DELETE FROM dishes WHERE id = ?",
                         (mappers.to_pk(dish_id),))


class StockRepository:
    """dish_stock 表：按「店铺 + 菜品 + 日期」维护库存，扣减用原子 UPDATE 防超卖。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    def get(self, shop_id: str, dish_id: str, on: date) -> DishStock | None:
        """查某日库存行。"""
        row = self._db.query_one(
            "SELECT * FROM dish_stock WHERE shop_id = ? AND dish_id = ? AND stock_date = ?",
            (mappers.to_pk(shop_id), mappers.to_pk(dish_id), on.isoformat()),
        )
        return mappers.stock_from_row(row) if row else None

    def list_for_shop(self, shop_id: str, on: date) -> dict[str, DishStock]:
        """某店某日全部库存，键为菜品 ID（菜品库存页一次取全）。"""
        rows = self._db.query_all(
            "SELECT * FROM dish_stock WHERE shop_id = ? AND stock_date = ?",
            (mappers.to_pk(shop_id), on.isoformat()),
        )
        return {mappers.entity_id(row["dish_id"]): mappers.stock_from_row(row)
                for row in rows}

    def set_quantity(self, shop_id: str, dish_id: str, on: date, quantity: int) -> None:
        """直接设置库存（商家补货/改库存，REQ-005）。"""
        self._db.execute(
            "INSERT INTO dish_stock (shop_id, dish_id, stock_date, quantity, updated_at) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(shop_id, dish_id, stock_date) DO UPDATE SET "
            "quantity = excluded.quantity, updated_at = excluded.updated_at",
            (mappers.to_pk(shop_id), mappers.to_pk(dish_id), on.isoformat(),
             quantity, mappers.to_iso(datetime.now())),
        )

    def deduct(self, shop_id: str, dish_id: str, on: date, count: int) -> bool:
        """原子扣减：``quantity >= count`` 才更新，返回是否成功（REQ-009 防超卖）。"""
        affected = self._db.execute(
            "UPDATE dish_stock SET quantity = quantity - ?, updated_at = ? "
            "WHERE shop_id = ? AND dish_id = ? AND stock_date = ? AND quantity >= ?",
            (count, mappers.to_iso(datetime.now()), mappers.to_pk(shop_id),
             mappers.to_pk(dish_id), on.isoformat(), count),
        )
        return affected > 0

    def replenish(self, shop_id: str, dish_id: str, on: date, count: int) -> None:
        """回补库存（未制作完成的订单取消/退款，REQ-018）。"""
        self._db.execute(
            "INSERT INTO dish_stock (shop_id, dish_id, stock_date, quantity, updated_at) "
            "VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(shop_id, dish_id, stock_date) DO UPDATE SET "
            "quantity = quantity + excluded.quantity, updated_at = excluded.updated_at",
            (mappers.to_pk(shop_id), mappers.to_pk(dish_id), on.isoformat(), count,
             mappers.to_iso(datetime.now())),
        )


class CartRepository:
    """carts / cart_items 表：一个顾客一个购物车，只存菜品与数量。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    def _cart_pk(self, customer_id: str, create: bool = False) -> int | None:
        """顾客购物车主键；``create=True`` 时不存在则建。"""
        customer_pk = mappers.to_pk(customer_id)
        row = self._db.query_one("SELECT id FROM carts WHERE customer_id = ?",
                                 (customer_pk,))
        if row is not None:
            return int(row["id"])
        if not create:
            return None
        now = mappers.to_iso(datetime.now())
        return _insert(self._db, "carts", {
            "customer_id": customer_pk, "created_at": now, "updated_at": now,
        })

    def load(self, customer_id: str) -> Cart:
        """读取购物车（含菜品名与现价），不存在时返回空车。"""
        cart_pk = self._cart_pk(customer_id)
        cart = Cart(cart_id=mappers.entity_id(cart_pk), customer_id=customer_id)
        if cart_pk is None:
            return cart
        rows = self._db.query_all(
            "SELECT ci.quantity, ci.dish_id, d.name AS dish_name, "
            "d.price_cents, d.shop_id FROM cart_items ci "
            "JOIN dishes d ON d.id = ci.dish_id WHERE ci.cart_id = ? ORDER BY ci.id",
            (cart_pk,),
        )
        cart.items = [mappers.cart_item_from_row(row) for row in rows]
        if rows:
            cart.shop_id = mappers.entity_id(rows[0]["shop_id"])
        return cart

    def add_item(self, customer_id: str, dish_id: str, quantity: int) -> None:
        """加入购物车；已存在则累加数量（REQ-007）。"""
        cart_pk = self._cart_pk(customer_id, create=True)
        self._db.execute(
            "INSERT INTO cart_items (cart_id, dish_id, quantity, added_at) "
            "VALUES (?, ?, ?, ?) ON CONFLICT(cart_id, dish_id) DO UPDATE SET "
            "quantity = quantity + excluded.quantity",
            (cart_pk, mappers.to_pk(dish_id), quantity, mappers.to_iso(datetime.now())),
        )
        self._touch(cart_pk)

    def set_quantity(self, customer_id: str, dish_id: str, quantity: int) -> None:
        """设置某项数量；``quantity <= 0`` 表示移除。"""
        cart_pk = self._cart_pk(customer_id, create=True)
        if quantity <= 0:
            self.remove_item(customer_id, dish_id)
            return
        self._db.execute(
            "UPDATE cart_items SET quantity = ? WHERE cart_id = ? AND dish_id = ?",
            (quantity, cart_pk, mappers.to_pk(dish_id)),
        )
        self._touch(cart_pk)

    def remove_item(self, customer_id: str, dish_id: str) -> None:
        """移除购物车项。"""
        cart_pk = self._cart_pk(customer_id)
        if cart_pk is None:
            return
        self._db.execute("DELETE FROM cart_items WHERE cart_id = ? AND dish_id = ?",
                         (cart_pk, mappers.to_pk(dish_id)))
        self._touch(cart_pk)

    def clear(self, customer_id: str) -> None:
        """清空购物车（下单成功后调用）。"""
        cart_pk = self._cart_pk(customer_id)
        if cart_pk is None:
            return
        self._db.execute("DELETE FROM cart_items WHERE cart_id = ?", (cart_pk,))
        self._touch(cart_pk)

    def _touch(self, cart_pk: int) -> None:
        """更新购物车时间戳。"""
        self._db.execute("UPDATE carts SET updated_at = ? WHERE id = ?",
                         (mappers.to_iso(datetime.now()), cart_pk))


class OrderRepository:
    """orders / order_items 表：订单读写与各角色的列表查询。"""

    #: 订单主查询：JOIN 店名，子查询带出退款到账时间
    _SELECT = (
        "SELECT o.*, s.name AS shop_name, "
        "(SELECT r.refunded_at FROM refund_records r "
        " WHERE r.order_id = o.id AND r.refunded_at IS NOT NULL "
        " ORDER BY r.refunded_at DESC LIMIT 1) AS refunded_at "
        "FROM orders o JOIN shops s ON s.id = o.shop_id"
    )

    def __init__(self, db: Database) -> None:
        self._db = db

    def pk(self, order_id: str) -> int | None:
        """订单实体 ID（order_no）→ 整数主键。"""
        value = self._db.scalar("SELECT id FROM orders WHERE order_no = ?", (order_id,))
        return None if value is None else int(value)

    def _items(self, order_pk: int, order_no: str) -> list[OrderItem]:
        """取订单明细（补 order_no 以便映射）。"""
        rows = self._db.query_all(
            "SELECT * FROM order_items WHERE order_id = ? ORDER BY id", (order_pk,))
        items: list[OrderItem] = []
        for row in rows:
            data = dict(row)
            data["order_no"] = order_no
            items.append(mappers.order_item_from_row(data))
        return items

    def _from_row(self, row: sqlite3.Row) -> Order:
        """行 → 订单实体（自动带明细）。"""
        return mappers.order_from_row(row, self._items(int(row["id"]), row["order_no"]))

    def by_id(self, order_id: str) -> Order | None:
        """按订单号查订单。"""
        row = self._db.query_one(f"{self._SELECT} WHERE o.order_no = ?", (order_id,))
        return self._from_row(row) if row else None

    def must_get(self, order_id: str) -> Order:
        """按订单号查订单，不存在抛 :class:`NotFoundError`。"""
        order = self.by_id(order_id)
        if order is None:
            raise NotFoundError(f"订单不存在：{order_id}")
        return order

    def by_request_no(self, request_no: str) -> Order | None:
        """按幂等请求号查订单（命中即重复提交，REQ-021）。"""
        row = self._db.query_one(f"{self._SELECT} WHERE o.request_no = ?", (request_no,))
        return self._from_row(row) if row else None

    def create(self, order: Order) -> Order:
        """新建订单与明细，返回落库后的实体。"""
        customer_pk = mappers.to_pk(order.customer_id)
        shop_pk = mappers.to_pk(order.shop_id)
        columns = mappers.order_columns(order, customer_pk, shop_pk)
        order_pk = _insert(self._db, "orders", columns)
        for item in order.items:
            _insert(self._db, "order_items",
                    mappers.order_item_columns(item, order_pk))
        return self.must_get(order.order_id)

    def save(self, order: Order) -> None:
        """更新订单状态与时间戳（状态迁移后调用）。"""
        order_pk = self.pk(order.order_id)
        if order_pk is None:
            raise NotFoundError(f"订单不存在：{order.order_id}")
        _update(self._db, "orders", mappers.order_update_columns(order),
                "id", order_pk)

    def claim_courier(
        self,
        order_id: str,
        courier_id: str,
        status: OrderStatus,
        moment: datetime,
    ) -> bool:
        """原子地占用骑手归属（条件更新，缺陷 D8）。

        仅当「订单尚无骑手且仍处于 ``status``」时更新命中；并发抢/派同一单时
        至多一个请求返回 ``True``，其余返回 ``False``，由服务层转成业务异常。
        ``moment`` 取自注入的时钟，保证测试与业务时间戳一致。
        """
        affected = self._db.execute(
            "UPDATE orders SET courier_id = ?, updated_at = ? "
            "WHERE order_no = ? AND courier_id IS NULL AND status = ?",
            (
                mappers.to_pk(courier_id),
                mappers.to_iso(moment),
                order_id,
                status.value,
            ),
        )
        return affected == 1

    def set_cancel_reason(self, order_id: str, reason: str) -> None:
        """记录取消/拒单原因。"""
        _update(self._db, "orders", {"cancel_reason": reason}, "id", self.pk(order_id))

    def mark_dispatch_notified(self, order_id: str, moment: datetime) -> None:
        """记录「已发超时未接单提醒」，避免定时扫描重复刷提醒。"""
        _update(self._db, "orders",
                {"dispatch_timeout_notified_at": mappers.to_iso(moment)},
                "id", self.pk(order_id))

    def list_for_customer(self, customer_id: str, statuses: Iterable[OrderStatus] | None = None,
                          limit: int = 100) -> list[Order]:
        """顾客订单列表（按下单时间倒序，可按状态筛选）。"""
        sql = f"{self._SELECT} WHERE o.customer_id = ?"
        params: list[Any] = [mappers.to_pk(customer_id)]
        if statuses is not None:
            values = [status.value for status in statuses]
            sql += f" AND o.status IN ({_placeholders(len(values))})"
            params.extend(values)
        sql += " ORDER BY o.created_at DESC LIMIT ?"
        params.append(limit)
        return [self._from_row(row) for row in self._db.query_all(sql, params)]

    def list_for_shop(self, shop_id: str, statuses: Iterable[OrderStatus] | None = None,
                      limit: int = 100) -> list[Order]:
        """商家订单工作台列表。"""
        sql = f"{self._SELECT} WHERE o.shop_id = ?"
        params: list[Any] = [mappers.to_pk(shop_id)]
        if statuses is not None:
            values = [status.value for status in statuses]
            sql += f" AND o.status IN ({_placeholders(len(values))})"
            params.extend(values)
        sql += " ORDER BY o.created_at DESC LIMIT ?"
        params.append(limit)
        return [self._from_row(row) for row in self._db.query_all(sql, params)]

    def list_active_for_courier(self, courier_id: str, limit: int = 50) -> list[Order]:
        """配送员在途订单（非终态）。"""
        sql = (f"{self._SELECT} WHERE o.courier_id = ? "
               f"AND o.status IN ({_placeholders(len(ACTIVE_STATUSES))}) "
               "ORDER BY o.created_at DESC LIMIT ?")
        params: list[Any] = [mappers.to_pk(courier_id), *ACTIVE_STATUSES, limit]
        return [self._from_row(row) for row in self._db.query_all(sql, params)]

    def list_ready_dispatch(self, limit: int = 50) -> list[Order]:
        """抢单池：待配送且未分配骑手的订单（REQ-012）。"""
        sql = (f"{self._SELECT} WHERE o.status = ? AND o.courier_id IS NULL "
               "ORDER BY o.dispatch_ready_at LIMIT ?")
        return [self._from_row(row) for row in
                self._db.query_all(sql, (OrderStatus.READY_TO_DISPATCH.value, limit))]

    def list_pending_pay(self, now: datetime) -> list[Order]:
        """待支付且已过支付时限的订单（待支付超时取消）。"""
        sql = f"{self._SELECT} WHERE o.status = ? AND o.payment_deadline_at <= ?"
        return [self._from_row(row) for row in self._db.query_all(
            sql, (OrderStatus.PENDING_PAYMENT.value, mappers.to_iso(now)))]

    def list_dispatch_timeout(self, deadline: datetime) -> list[Order]:
        """待配送超时未接单且未提醒过的订单（REQ-013）。"""
        sql = (f"{self._SELECT} WHERE o.status = ? AND o.courier_id IS NULL "
               "AND o.dispatch_ready_at IS NOT NULL AND o.dispatch_ready_at <= ? "
               "AND o.dispatch_timeout_notified_at IS NULL")
        return [self._from_row(row) for row in self._db.query_all(
            sql, (OrderStatus.READY_TO_DISPATCH.value, mappers.to_iso(deadline)))]

    def list_delivered_before(self, deadline: datetime) -> list[Order]:
        """已送达且超时未确认收货的订单（REQ-022 自动完成）。"""
        sql = (f"{self._SELECT} WHERE o.status = ? AND o.delivered_at IS NOT NULL "
               "AND o.delivered_at <= ?")
        return [self._from_row(row) for row in self._db.query_all(
            sql, (OrderStatus.DELIVERED.value, mappers.to_iso(deadline)))]

    def count_by_status(self, shop_id: str | None = None) -> dict[str, int]:
        """按状态统计订单数（商家工作台/统计页）。"""
        sql = "SELECT status, COUNT(*) AS amount FROM orders"
        params: list[Any] = []
        if shop_id is not None:
            sql += " WHERE shop_id = ?"
            params.append(mappers.to_pk(shop_id))
        sql += " GROUP BY status"
        return {row["status"]: int(row["amount"])
                for row in self._db.query_all(sql, params)}

    def daily_summary(self, shop_id: str, since: datetime) -> list[sqlite3.Row]:
        """按天下单数与营业额（商家营业统计页，REQ-025）。

        营业额只累计「已完成」订单（缺陷 D3）：已退款/退款中/待支付/配送失败
        都不再计入，与平台看板 GMV 的口径保持一致。``orders`` 仍是下单口径
        （只排除已取消），用于展示当日单量。
        """
        return self._db.query_all(
            "SELECT substr(created_at, 1, 10) AS day, COUNT(*) AS orders, "
            "SUM(CASE WHEN status = ? THEN payable_cents ELSE 0 END) AS revenue_cents "
            "FROM orders WHERE shop_id = ? AND created_at >= ? "
            "AND status NOT IN ('已取消') GROUP BY day ORDER BY day",
            (
                OrderStatus.COMPLETED.value,
                mappers.to_pk(shop_id),
                mappers.to_iso(since),
            ),
        )


class PriceChangeRepository:
    """price_change_requests 表：改价申请的发起与顾客回应（REQ-015）。"""

    _SELECT = (
        "SELECT p.*, o.order_no AS order_no FROM price_change_requests p "
        "JOIN orders o ON o.id = p.order_id"
    )

    def __init__(self, db: Database) -> None:
        self._db = db

    def by_id(self, request_id: str) -> PriceChangeRequest | None:
        """按申请 ID 查改价申请。"""
        row = self._db.query_one(f"{self._SELECT} WHERE p.id = ?",
                                 (mappers.to_pk(request_id),))
        return mappers.price_change_from_row(row) if row else None

    def pending_for(self, order_id: str) -> PriceChangeRequest | None:
        """某订单当前「待确认」的改价申请。"""
        row = self._db.query_one(
            f"{self._SELECT} WHERE o.order_no = ? AND p.status = '待确认'",
            (order_id,))
        return mappers.price_change_from_row(row) if row else None

    def create(self, request: PriceChangeRequest, order_id: str,
               requested_by: str) -> str:
        """新建改价申请，返回申请 ID。"""
        order_pk = self._db.scalar("SELECT id FROM orders WHERE order_no = ?",
                                   (order_id,))
        columns = mappers.price_change_columns(
            request, int(order_pk), mappers.to_pk(requested_by) or 0)
        return mappers.entity_id(_insert(self._db, "price_change_requests", columns))

    def respond(self, request_id: str, accepted: bool, moment: datetime) -> None:
        """顾客同意/拒绝改价（REQ-015）。"""
        _update(self._db, "price_change_requests", {
            "status": "已同意" if accepted else "已拒绝",
            "responded_at": mappers.to_iso(moment),
        }, "id", mappers.to_pk(request_id))

    def expire_pending(self, order_id: str) -> None:
        """订单离开「已支付待接单」时把残留申请置为已失效。"""
        order_pk = self._db.scalar("SELECT id FROM orders WHERE order_no = ?",
                                   (order_id,))
        self._db.execute(
            "UPDATE price_change_requests SET status = '已失效' "
            "WHERE order_id = ? AND status = '待确认'", (order_pk,))


class DeliveryRepository:
    """delivery_records 表：抢单/取餐/送达/失败（REQ-012/019/020）。"""

    _SELECT = (
        "SELECT d.*, o.order_no AS order_no FROM delivery_records d "
        "JOIN orders o ON o.id = d.order_id"
    )

    def __init__(self, db: Database) -> None:
        self._db = db

    def by_order(self, order_id: str) -> DeliveryRecord | None:
        """查某订单的配送记录。"""
        row = self._db.query_one(f"{self._SELECT} WHERE o.order_no = ?", (order_id,))
        return mappers.delivery_from_row(row) if row else None

    def list_by_courier(self, courier_id: str) -> list[DeliveryRecord]:
        """配送员的历史配送记录。"""
        rows = self._db.query_all(
            f"{self._SELECT} WHERE d.courier_id = ? ORDER BY d.assigned_at DESC",
            (mappers.to_pk(courier_id),))
        return [mappers.delivery_from_row(row) for row in rows]

    def create(self, record: DeliveryRecord, status: str) -> str:
        """新建配送记录，返回记录 ID。"""
        order_pk = self._db.scalar("SELECT id FROM orders WHERE order_no = ?",
                                   (record.order_id,))
        columns = mappers.delivery_columns(
            record, int(order_pk), mappers.to_pk(record.courier_id) or 0, status)
        return mappers.entity_id(_insert(self._db, "delivery_records", columns))

    def update(self, record: DeliveryRecord, status: str) -> None:
        """更新配送记录状态与时间点。"""
        record_pk = mappers.to_pk(record.delivery_id)
        columns = mappers.delivery_columns(record, 0, 0, status)
        for key in ("order_id", "courier_id", "assign_type", "assigned_at"):
            columns.pop(key)
        _update(self._db, "delivery_records", columns, "id", record_pk)


class RefundRepository:
    """refund_records 表：退款落库与到账（REQ-016~018）。"""

    _SELECT = (
        "SELECT r.*, o.order_no AS order_no FROM refund_records r "
        "JOIN orders o ON o.id = r.order_id"
    )

    def __init__(self, db: Database) -> None:
        self._db = db

    def by_order(self, order_id: str) -> list[RefundRecord]:
        """某订单的全部退款记录。"""
        rows = self._db.query_all(f"{self._SELECT} WHERE o.order_no = ? "
                                  "ORDER BY r.id", (order_id,))
        return [mappers.refund_from_row(row) for row in rows]

    def create(self, record: RefundRecord) -> str:
        """新建退款记录，返回退款单号。"""
        order_pk = self._db.scalar("SELECT id FROM orders WHERE order_no = ?",
                                   (record.order_id,))
        columns = mappers.refund_columns(record, int(order_pk),
                                         mappers.to_pk(record.operator_id))
        _insert(self._db, "refund_records", columns)
        return record.refund_id

    def mark_refunded(self, refund_id: str, moment: datetime) -> None:
        """标记退款到账（S9→S10）。"""
        _update(self._db, "refund_records", {
            "status": "已退款",
            "refunded_at": mappers.to_iso(moment),
        }, "refund_no", refund_id)

    def list_pending(self, limit: int = 50) -> list[RefundRecord]:
        """处理中的退款（管理端可查）。"""
        rows = self._db.query_all(
            f"{self._SELECT} WHERE r.status = '处理中' ORDER BY r.id DESC LIMIT ?",
            (limit,))
        return [mappers.refund_from_row(row) for row in rows]


class ReviewRepository:
    """reviews 表：订单评价与店铺评分（REQ-022/023）。"""

    _SELECT = ("SELECT v.*, o.order_no AS order_no, o.shop_id AS shop_id "
               "FROM reviews v JOIN orders o ON o.id = v.order_id")

    def __init__(self, db: Database) -> None:
        self._db = db

    def by_order(self, order_id: str) -> Review | None:
        """某订单的评价（订单 1:0..1 评价）。"""
        row = self._db.query_one(f"{self._SELECT} WHERE o.order_no = ?", (order_id,))
        return mappers.review_from_row(row) if row else None

    def list_by_shop(self, shop_id: str, limit: int = 50) -> list[Review]:
        """某店铺的评价列表。"""
        rows = self._db.query_all(
            f"{self._SELECT} WHERE o.shop_id = ? ORDER BY v.created_at DESC LIMIT ?",
            (mappers.to_pk(shop_id), limit))
        return [mappers.review_from_row(row) for row in rows]

    def average_rating(self, shop_id: str) -> float:
        """店铺平均分（无评价返回 0.0）。"""
        value = self._db.scalar(
            "SELECT AVG(v.rating) FROM reviews v JOIN orders o ON o.id = v.order_id "
            "WHERE o.shop_id = ?", (mappers.to_pk(shop_id),))
        return float(value) if value is not None else 0.0

    def create(self, review: Review) -> str:
        """新建评价（同一订单只能一条，靠唯一索引兜底）。"""
        order_pk = self._db.scalar("SELECT id FROM orders WHERE order_no = ?",
                                   (review.order_id,))
        columns = mappers.review_columns(
            review, int(order_pk), mappers.to_pk(review.customer_id) or 0)
        return mappers.entity_id(_insert(self._db, "reviews", columns))


class DisputeRepository:
    """dispute_records 表：纠纷上报与平台裁决（REQ-019/020）。"""

    _SELECT = ("SELECT d.*, o.order_no AS order_no FROM dispute_records d "
               "JOIN orders o ON o.id = d.order_id")

    def __init__(self, db: Database) -> None:
        self._db = db

    def by_id(self, dispute_id: str) -> DisputeRecord | None:
        """按 ID 查纠纷。"""
        row = self._db.query_one(f"{self._SELECT} WHERE d.id = ?",
                                 (mappers.to_pk(dispute_id),))
        return mappers.dispute_from_row(row) if row else None

    def list_disputes(self, status: str | None = None, limit: int = 100) -> list[DisputeRecord]:
        """纠纷列表（管理端治理台），可按状态过滤。"""
        sql = self._SELECT
        params: list[Any] = []
        if status:
            sql += " WHERE d.status = ?"
            params.append(status)
        sql += " ORDER BY d.created_at DESC LIMIT ?"
        params.append(limit)
        return [mappers.dispute_from_row(row) for row in self._db.query_all(sql, params)]

    def create(self, dispute: DisputeRecord) -> str:
        """新建纠纷记录，返回 ID。"""
        order_pk = self._db.scalar("SELECT id FROM orders WHERE order_no = ?",
                                   (dispute.order_id,))
        columns = mappers.dispute_columns(
            dispute, int(order_pk), mappers.to_pk(dispute.complainant_id))
        return mappers.entity_id(_insert(self._db, "dispute_records", columns))

    def update(self, dispute: DisputeRecord) -> None:
        """更新裁决结果。"""
        columns = mappers.dispute_columns(dispute, 0, None)
        for key in ("order_id", "dispute_type", "reason", "raised_by", "created_at"):
            columns.pop(key)
        _update(self._db, "dispute_records", columns, "id",
                mappers.to_pk(dispute.dispute_id))


class LogRepository:
    """operation_logs 表：操作审计与订单时间线（REQ-027/028）。"""

    _SELECT = ("SELECT l.*, o.order_no AS order_no FROM operation_logs l "
               "LEFT JOIN orders o ON o.id = l.order_id")

    def __init__(self, db: Database) -> None:
        self._db = db

    def append(self, log: OperationLog, order_id: str = "", shop_id: str = "") -> str:
        """写一条审计日志，返回日志 ID。"""
        columns = mappers.log_columns(log)
        columns["order_id"] = None
        if order_id:
            columns["order_id"] = self._db.scalar(
                "SELECT id FROM orders WHERE order_no = ?", (order_id,))
        columns["shop_id"] = mappers.to_pk(shop_id) or None
        return mappers.entity_id(_insert(self._db, "operation_logs", columns))

    def timeline(self, order_id: str, limit: int = 50) -> list[OperationLog]:
        """某订单的操作时间线（订单详情页六节点时间线 + 日志）。"""
        rows = self._db.query_all(
            f"{self._SELECT} WHERE o.order_no = ? ORDER BY l.created_at LIMIT ?",
            (order_id, limit))
        return [mappers.log_from_row(row) for row in rows]

    def search(self, actor_id: str = "", action: str = "", target_type: str = "",
               limit: int = 200) -> list[OperationLog]:
        """按操作人/动作/对象类型检索日志（管理端日志页）。"""
        conditions: list[str] = []
        params: list[Any] = []
        if actor_id:
            conditions.append("l.actor_id = ?")
            params.append(mappers.to_pk(actor_id))
        if action:
            conditions.append("l.action LIKE ?")
            params.append(f"%{action}%")
        if target_type:
            conditions.append("l.target_type = ?")
            params.append(target_type)
        sql = self._SELECT
        if conditions:
            sql += " WHERE " + " AND ".join(conditions)
        sql += " ORDER BY l.created_at DESC LIMIT ?"
        params.append(limit)
        return [mappers.log_from_row(row) for row in self._db.query_all(sql, params)]


class ConfigRepository:
    """system_config 表：三个时间阈值的读写（REQ-013/022/029）。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    def all(self) -> list[SystemConfig]:
        """全部系统参数（管理端参数页）。"""
        rows = self._db.query_all("SELECT * FROM system_config ORDER BY config_key")
        return [mappers.config_from_row(row) for row in rows]

    def get(self, key: str) -> SystemConfig | None:
        """按 key 取参数。"""
        row = self._db.query_one("SELECT * FROM system_config WHERE config_key = ?",
                                 (key,))
        return mappers.config_from_row(row) if row else None

    def get_int(self, key: str, default: int = 0) -> int:
        """取整数参数值；不存在时返回默认值。"""
        config = self.get(key)
        return config.value if config is not None else default

    def set(self, key: str, value: int, updated_by: str = "") -> None:
        """写入参数值（范围校验由服务层做）。"""
        self._db.execute(
            "UPDATE system_config SET config_value = ?, updated_at = ?, updated_by = ? "
            "WHERE config_key = ?",
            (str(value), mappers.to_iso(datetime.now()),
             mappers.to_pk(updated_by) or None, key),
        )


class IdempotencyRepository:
    """idempotency 表：下单请求号的幂等存储（REQ-021）。"""

    def __init__(self, db: Database) -> None:
        self._db = db

    def find(self, request_no: str) -> str:
        """命中则返回原订单号，未命中返回空串。"""
        row = self._db.query_one(
            "SELECT o.order_no AS order_no FROM idempotency i "
            "JOIN orders o ON o.id = i.order_id WHERE i.request_no = ?",
            (request_no,))
        return row["order_no"] if row else ""

    def remember(self, request_no: str, order_id: str) -> None:
        """记录请求号与订单的对应关系。"""
        order_pk = self._db.scalar("SELECT id FROM orders WHERE order_no = ?",
                                   (order_id,))
        _insert(self._db, "idempotency", {
            "request_no": request_no,
            "order_id": int(order_pk),
            "created_at": mappers.to_iso(datetime.now()),
        })
