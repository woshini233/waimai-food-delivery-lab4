"""商品与店铺服务（M2）：顾客浏览菜单、商家维护菜品/库存/营业状态。

* 顾客侧只读：店铺列表、店铺菜单（含当日库存与均分）；
* 商家侧写：新增/编辑菜品、上下架、设置当日库存、补货、店铺营业开关；
* 库存的唯一写入口是 :class:`~waimai.data.repositories.StockRepository`，
  下单扣减由 M3/M4 调用同一仓储，避免出现两套库存口径。
"""

from __future__ import annotations

import sqlite3
from datetime import date

from waimai.data.database import Database
from waimai.data.repositories import (
    DishRepository,
    LogRepository,
    ReviewRepository,
    ShopRepository,
    StockRepository,
)
from waimai.domain.entities import Dish, OperationLog, Session, Shop
from waimai.domain.enums import Permission
from waimai.domain.errors import NotFoundError, PermissionDeniedError, ValidationError
from waimai.domain.rules import require_permission
from waimai.infra.clock import Clock
from waimai.infra.ids import new_dish_id, new_log_id
from waimai.services.views import ShopMenu, StockLine


class CatalogService:
    """店铺与菜品库存服务（M2）。"""

    def __init__(  # pylint: disable=too-many-arguments
        self,
        db: Database,
        shops: ShopRepository,
        dishes: DishRepository,
        stocks: StockRepository,
        reviews: ReviewRepository,
        logs: LogRepository,
        clock: Clock,
    ) -> None:
        self._db = db
        self._shops = shops
        self._dishes = dishes
        self._stocks = stocks
        self._reviews = reviews
        self._logs = logs
        self._clock = clock

    # ---- 顾客侧浏览 ----

    def list_shops(self, keyword: str = "") -> list[Shop]:
        """店铺列表（按关键词搜店名/地址；空关键词返回全部）。"""
        return self._shops.search(keyword.strip())

    def shop_menu(self, shop_id: str, on: date | None = None) -> ShopMenu:
        """店铺点餐页数据：店铺 + 上架菜品 + 当日库存 + 分类 + 均分。"""
        shop = self._shops.by_id(shop_id)
        if shop is None:
            raise NotFoundError("店铺不存在")
        day = on or self._clock.now().date()
        dishes = self._dishes.list_by_shop(shop_id, include_off_sale=False)
        stock = self._stocks.list_for_shop(shop_id, day)
        categories: list[str] = []
        for dish in dishes:
            if dish.category not in categories:
                categories.append(dish.category)
        return ShopMenu(
            shop=shop,
            dishes=dishes,
            stock=stock,
            categories=categories,
            average_rating=self._reviews.average_rating(shop_id),
        )

    def dish(self, dish_id: str) -> Dish:
        """按 ID 取菜品（不存在抛 :class:`NotFoundError`）。"""
        dish = self._dishes.by_id(dish_id)
        if dish is None:
            raise NotFoundError("菜品不存在")
        return dish

    # ---- 商家侧维护 ----

    def stock_lines(self, session: Session, on: date | None = None) -> list[StockLine]:
        """商家库存页：全部菜品（含下架）与当日库存。"""
        shop = self._own_shop(session)
        day = on or self._clock.now().date()
        dishes = self._dishes.list_by_shop(shop.shop_id, include_off_sale=True)
        stock = self._stocks.list_for_shop(shop.shop_id, day)
        return [
            StockLine(
                dish=dish,
                on_sale=dish.is_on_sale,
                quantity=stock[dish.dish_id].qty if dish.dish_id in stock else 0,
                on_date=day,
            )
            for dish in dishes
        ]

    def create_dish(
        self,
        session: Session,
        name: str,
        price_cents: int,
        category: str = "主食",
        description: str = "",
    ) -> Dish:
        """商家新增菜品（REQ-004）。"""
        require_permission(session, Permission.DISH_MANAGE)
        shop = self._own_shop(session)
        if not name.strip():
            raise ValidationError("菜品名称不能为空")
        if price_cents <= 0:
            raise ValidationError("菜品价格必须大于 0")
        dish = Dish(
            dish_id=new_dish_id(self._clock.now()),
            shop_id=shop.shop_id,
            name=name.strip(),
            price_cents=price_cents,
            category=category.strip() or "其他",
            description=description.strip(),
        )
        with self._db.transaction():
            self._ensure_name_unique(shop.shop_id, dish.name)
            try:
                dish_id = self._dishes.create(dish)
            except sqlite3.IntegrityError as exc:
                raise ValidationError(f"菜品「{dish.name}」已存在，请换一个名称") from exc
            self._log(session, "新增菜品", dish_id)
        created = self._dishes.by_id(dish_id)
        if created is None:  # pragma: no cover
            raise NotFoundError("菜品创建失败")
        return created

    def update_dish(
        self,
        session: Session,
        dish_id: str,
        name: str | None = None,
        price_cents: int | None = None,
        category: str | None = None,
        description: str | None = None,
    ) -> Dish:
        """商家编辑菜品信息（名称/价格/分类/描述），价格改动只影响后续订单。"""
        require_permission(session, Permission.DISH_MANAGE)
        dish = self._own_dish(session, dish_id)
        if name is not None:
            if not name.strip():
                raise ValidationError("菜品名称不能为空")
            dish.name = name.strip()
        if price_cents is not None:
            dish.change_price(price_cents)
        if category is not None:
            dish.category = category.strip() or "其他"
        if description is not None:
            dish.description = description.strip()
        with self._db.transaction():
            if name is not None:
                self._ensure_name_unique(dish.shop_id, dish.name, dish.dish_id)
            try:
                self._dishes.update(dish)
            except sqlite3.IntegrityError as exc:
                raise ValidationError(f"菜品「{dish.name}」已存在，请换一个名称") from exc
            self._log(session, "编辑菜品", dish_id)
        return self.dish(dish_id)

    def set_on_sale(self, session: Session, dish_id: str, on_sale: bool) -> Dish:
        """菜品上架/下架。"""
        require_permission(session, Permission.DISH_MANAGE)
        dish = self._own_dish(session, dish_id)
        if on_sale:
            dish.put_on_sale()
            action = "上架菜品"
        else:
            dish.take_off_sale()
            action = "下架菜品"
        with self._db.transaction():
            self._dishes.update(dish)
            self._log(session, action, dish_id)
        return self.dish(dish_id)

    def set_stock(self, session: Session, dish_id: str, quantity: int) -> int:
        """设置某菜品当日库存（商家每日备货，REQ-005）。"""
        require_permission(session, Permission.STOCK_REPLENISH)
        dish = self._own_dish(session, dish_id)
        if quantity < 0:
            raise ValidationError("库存不能为负数")
        day = self._clock.now().date()
        with self._db.transaction():
            self._stocks.set_quantity(dish.shop_id, dish.dish_id, day, quantity)
            self._log(session, "调整库存", dish_id, detail=f"当日库存 {quantity}")
        stock = self._stocks.get(dish.shop_id, dish.dish_id, day)
        return stock.qty if stock else quantity

    def top_up_stock(self, session: Session, dish_id: str, count: int) -> int:
        """补货：在当日库存上增加 count（REQ-005）。"""
        require_permission(session, Permission.STOCK_REPLENISH)
        dish = self._own_dish(session, dish_id)
        if count <= 0:
            raise ValidationError("补货数量必须大于 0")
        day = self._clock.now().date()
        with self._db.transaction():
            self._stocks.replenish(dish.shop_id, dish.dish_id, day, count)
            self._log(session, "补货", dish_id, detail=f"+{count}")
        stock = self._stocks.get(dish.shop_id, dish.dish_id, day)
        return stock.qty if stock else count

    def set_shop_open(self, session: Session, is_open: bool) -> Shop:
        """店铺营业/休息开关（休息中顾客不能下单）。"""
        require_permission(session, Permission.SHOP_MANAGE)
        shop = self._own_shop(session)
        shop.switch(is_open)
        with self._db.transaction():
            self._shops.update(shop)
            self._log(session, "开始营业" if is_open else "暂停营业", shop.shop_id)
        return self._own_shop(session)

    def update_shop(
        self,
        session: Session,
        name: str | None = None,
        address: str | None = None,
        description: str | None = None,
        open_time: str | None = None,
        close_time: str | None = None,
    ) -> Shop:
        """编辑店铺资料（REQ-006）。"""
        require_permission(session, Permission.SHOP_MANAGE)
        shop = self._own_shop(session)
        if name is not None and name.strip():
            shop.name = name.strip()
        if address is not None:
            shop.address = address.strip()
        if description is not None:
            shop.description = description.strip()
        if open_time is not None:
            shop.open_time = open_time
        if close_time is not None:
            shop.close_time = close_time
        with self._db.transaction():
            self._shops.update(shop)
            self._log(session, "编辑店铺资料", shop.shop_id)
        return self._own_shop(session)

    def my_shop(self, session: Session) -> Shop:
        """当前商家的店铺。"""
        return self._own_shop(session)

    # ---- 内部 ----

    def _ensure_name_unique(
        self, shop_id: str, name: str, exclude_dish_id: str = ""
    ) -> None:
        """同一店铺内菜品名必须唯一（缺陷 D2）。

        ``dishes`` 表有 ``UNIQUE(shop_id, name)``，但服务层若不预检，SQLite 的
        :class:`sqlite3.IntegrityError` 会越过服务边界直接抛给调用方（实验三
        REV-111 同类问题）。这里在事务内预检，配合上面的 IntegrityError 兜底，
        保证并发下也只会得到 :class:`ValidationError`。
        """
        for other in self._dishes.list_by_shop(shop_id, include_off_sale=True):
            if other.name == name and other.dish_id != exclude_dish_id:
                raise ValidationError(f"菜品「{name}」已存在，请换一个名称")

    def _own_shop(self, session: Session) -> Shop:
        shop = self._shops.by_owner(session.user_id)
        if shop is None:
            raise NotFoundError("当前账号尚未绑定店铺")
        return shop

    def _own_dish(self, session: Session, dish_id: str) -> Dish:
        shop = self._own_shop(session)
        dish = self._dishes.by_id(dish_id)
        if dish is None:
            raise NotFoundError("菜品不存在")
        if dish.shop_id != shop.shop_id:
            raise PermissionDeniedError("只能维护自己店铺的菜品")
        return dish

    def _log(
        self, session: Session, action: str, target_id: str, detail: str = ""
    ) -> None:
        moment = self._clock.now()
        log = OperationLog(
            log_id=new_log_id(moment),
            actor_id=session.user_id,
            actor_role=session.role,
            action=action,
            target_type="dish",
            target_id=target_id,
            detail=detail or action,
            created_at=moment,
        )
        self._logs.append(log, shop_id=session.shop_id)
