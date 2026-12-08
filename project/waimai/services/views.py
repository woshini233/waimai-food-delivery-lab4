"""服务层返回给界面的只读视图对象。

界面不直接拼装实体之间的关系，而是消费这里定义的「页面数据包」：
一屏需要的数据一次取齐，避免 UI 里出现跨服务的多次调用；同时这些对象只读，
不会被界面误改后污染领域实体。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date

from waimai.domain.entities import Cart, Dish, DishStock, Order, Shop


@dataclass(frozen=True)
class ShopMenu:
    """店铺点餐页：店铺信息 + 菜品列表 + 当日库存。"""

    shop: Shop
    dishes: list[Dish]
    stock: dict[str, DishStock]
    categories: list[str]
    average_rating: float = 0.0

    def stock_of(self, dish_id: str) -> int:
        """某菜品当日剩余库存（没有库存行视为 0）。"""
        item = self.stock.get(dish_id)
        return item.qty if item else 0


@dataclass
class CartView:
    """购物车 / 确认订单页：明细 + 费用 + 校验警告。"""

    cart: Cart
    shop: Shop | None
    goods_total_cents: int = 0
    delivery_fee_cents: int = 0
    packing_fee_cents: int = 0
    payable_cents: int = 0
    warnings: list[str] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        """购物车是否为空。"""
        return not self.cart.items

    @property
    def can_checkout(self) -> bool:
        """是否存在阻断下单的警告。"""
        return not any(self.warnings)


@dataclass(frozen=True)
class OrderDetail:
    """订单详情页：订单 + 审核时间线 + 退款/评价等附属信息。"""

    order: Order
    timeline: list[tuple[str, str, str]]  # (时间, 事件, 说明)
    refund_note: str = ""
    review_note: str = ""


@dataclass(frozen=True)
class StockLine:
    """商家库存页的一行：菜品 + 当日库存。"""

    dish: Dish
    on_sale: bool
    quantity: int
    on_date: date = field(default_factory=date.today)

    @property
    def stock_date(self) -> date:
        """库存日期（页面标题展示用，跟随查询日期而非系统当天）。"""
        return self.on_date
