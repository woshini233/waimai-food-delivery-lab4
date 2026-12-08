"""购物车服务（M3）：加购、改数量、删除、结算预览。

购物车只保存「菜品 + 数量」，价格在结算预览与下单时按当前菜单价重新计算；
下单成功后才把价格快照写进订单明细（REQ-021 价格快照），因此商家改价不会影响已下单订单。
跨店限制：一个购物车只能装同一家店的菜，换店需先清空（与实验二界面一致）。
"""

from __future__ import annotations

from waimai.data.database import Database
from waimai.data.repositories import CartRepository, DishRepository, ShopRepository, StockRepository
from waimai.domain.entities import Cart, Dish, Shop
from waimai.domain.errors import NotFoundError, ValidationError
from waimai.domain.rules import MAX_ITEM_QTY, validate_item_qty
from waimai.infra.clock import Clock
from waimai.services.views import CartView


class CartService:
    """购物车用例（M3）。"""

    def __init__(  # pylint: disable=too-many-arguments
        self,
        db: Database,
        carts: CartRepository,
        dishes: DishRepository,
        shops: ShopRepository,
        stocks: StockRepository,
        clock: Clock,
    ) -> None:
        self._db = db
        self._carts = carts
        self._dishes = dishes
        self._shops = shops
        self._stocks = stocks
        self._clock = clock

    # ---- 读 ----

    def view(self, customer_id: str) -> CartView:
        """购物车页/确认订单页数据：明细 + 费用 + 阻断提示。"""
        cart = self._carts.load(customer_id)
        return self.build_view(cart)

    def build_view(self, cart: Cart) -> CartView:
        """由购物车实体组装页面视图（下单前也会复用）。"""
        if not cart.items:
            return CartView(cart=cart, shop=None)
        shop = self._shops.by_id(cart.shop_id)
        goods = sum(item.subtotal_cents() for item in cart.items)
        delivery = shop.delivery_fee_cents if shop else 0
        packing = shop.packing_fee_cents if shop else 0
        view = CartView(
            cart=cart,
            shop=shop,
            goods_total_cents=goods,
            delivery_fee_cents=delivery,
            packing_fee_cents=packing,
            payable_cents=goods + delivery + packing,
        )
        view.warnings.extend(self._warnings(view))
        return view

    # ---- 写 ----

    def add(self, customer_id: str, dish_id: str, quantity: int = 1) -> CartView:
        """加购：校验菜品上架、同店、库存与单品数量上限。"""
        validate_item_qty(quantity)
        dish = self._require_dish(dish_id)
        cart = self._carts.load(customer_id)
        if cart.items and cart.shop_id != dish.shop_id:
            raise ValidationError(
                f"购物车已有「{self._shop_name(cart.shop_id)}」的菜品，请先清空再换店下单"
            )
        current = next((item.qty for item in cart.items if item.dish_id == dish_id), 0)
        if current + quantity > MAX_ITEM_QTY:
            raise ValidationError(f"单个菜品最多购买 {MAX_ITEM_QTY} 份")
        self._ensure_stock(dish, current + quantity)
        with self._db.transaction():
            self._carts.add_item(customer_id, dish_id, quantity)
        return self.view(customer_id)

    def set_quantity(self, customer_id: str, dish_id: str, quantity: int) -> CartView:
        """直接设置某菜品数量；``quantity=0`` 等价于删除。"""
        if quantity == 0:
            return self.remove(customer_id, dish_id)
        validate_item_qty(quantity)
        dish = self._require_dish(dish_id)
        self._ensure_stock(dish, quantity)
        with self._db.transaction():
            self._carts.set_quantity(customer_id, dish_id, quantity)
        return self.view(customer_id)

    def remove(self, customer_id: str, dish_id: str) -> CartView:
        """从购物车删除某菜品。"""
        with self._db.transaction():
            self._carts.remove_item(customer_id, dish_id)
        return self.view(customer_id)

    def clear(self, customer_id: str) -> CartView:
        """清空购物车（换店或下单成功后调用）。"""
        with self._db.transaction():
            self._carts.clear(customer_id)
        return self.view(customer_id)

    # ---- 内部 ----

    def _require_dish(self, dish_id: str) -> Dish:
        dish = self._dishes.by_id(dish_id)
        if dish is None:
            raise NotFoundError("菜品不存在")
        if not dish.is_on_sale:
            raise ValidationError(f"「{dish.name}」已下架")
        return dish

    def _ensure_stock(self, dish: Dish, wanted: int) -> None:
        day = self._clock.now().date()
        stock = self._stocks.get(dish.shop_id, dish.dish_id, day)
        left = stock.qty if stock else 0
        if wanted > left:
            raise ValidationError(f"「{dish.name}」今日仅剩 {left} 份")

    def _shop_name(self, shop_id: str) -> str:
        shop: Shop | None = self._shops.by_id(shop_id)
        return shop.name if shop else "其他店铺"

    def _warnings(self, view: CartView) -> list[str]:
        warnings: list[str] = []
        shop = view.shop
        if shop is None:
            return warnings
        now = self._clock.now()
        if not shop.accepting_orders(now):
            warnings.append("店铺当前休息中，暂不能下单")
        if shop.min_order_cents and view.goods_total_cents < shop.min_order_cents:
            warnings.append(f"未达起送价（满 {shop.min_order_cents / 100:.0f} 元起送）")
        day = now.date()
        for item in view.cart.items:
            # 缺陷 D5：加购后商家可能下架菜品，结算/下单前必须重新校验上架状态，
            # 否则「已下架」的菜仍能下单成功。
            dish = self._dishes.by_id(item.dish_id)
            if dish is None or not dish.is_on_sale:
                warnings.append(f"「{item.dish_name}」已下架，请从购物车移除")
                continue
            stock = self._stocks.get(shop.shop_id, item.dish_id, day)
            left = stock.qty if stock else 0
            if left < item.qty:
                warnings.append(f"「{item.dish_name}」库存不足（剩余 {left} 份）")
        return warnings
