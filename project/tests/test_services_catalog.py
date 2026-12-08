"""商品/店铺/库存服务测试（M2，REQ-003/004/005/006/025）。

重点覆盖三层边界：点餐页只展示上架菜、库存按日隔离、商家只能维护自己店的菜。
"""

from __future__ import annotations

import pytest

from waimai.domain.enums import Role
from waimai.domain.errors import (
    NotFoundError,
    PermissionDeniedError,
    ValidationError,
)


def _merchant_with_shop(factory, *, stock: int = 10, price_cents: int = 2500):
    """建商家 + 店铺 + 一道菜 + 当日库存；返回（商家, 店铺, 菜品）。"""
    merchant = factory.user(Role.MERCHANT)
    shop = factory.shop(merchant.user_id)
    dish = factory.dish(shop.shop_id, price_cents=price_cents)
    factory.stock(shop.shop_id, dish.dish_id, quantity=stock)
    return factory.users.by_id(merchant.user_id), shop, dish


def test_list_shops_keyword_filters(factory, catalog) -> None:
    """店铺列表按店名/地址关键词过滤。"""
    first = factory.user(Role.MERCHANT)
    factory.shop(first.user_id, name="仙林小厨")
    second = factory.user(Role.MERCHANT)
    factory.shop(second.user_id, name="鼓楼面馆", address="南京市鼓楼区")

    assert {shop.name for shop in catalog.list_shops()} >= {"仙林小厨", "鼓楼面馆"}
    found = catalog.list_shops("鼓楼")
    assert [shop.name for shop in found] == ["鼓楼面馆"]


def test_shop_menu_returns_menu_stock_and_categories(factory, catalog) -> None:
    """点餐页：上架菜 + 当日库存 + 分类；库存不足并不隐藏菜品。"""
    _, shop, dish = _merchant_with_shop(factory, stock=3)
    factory.dish(shop.shop_id, name="牛肉面", category="主食", price_cents=1800)

    menu = catalog.shop_menu(shop.shop_id)

    assert menu.shop.shop_id == shop.shop_id
    assert {item.name for item in menu.dishes} >= {"宫保鸡丁", "牛肉面"}
    assert set(menu.categories) == {"热菜", "主食"}
    assert menu.stock_of(dish.dish_id) == 3
    assert menu.average_rating == 0.0


def test_shop_menu_excludes_off_sale_dish(factory, catalog) -> None:
    """下架菜不出现在顾客点餐页（REQ-004）。"""
    _, shop, _ = _merchant_with_shop(factory)
    off = factory.dish(shop.shop_id, name="已下架菜", is_on_sale=False)

    menu = catalog.shop_menu(shop.shop_id)

    assert off.dish_id not in {item.dish_id for item in menu.dishes}


def test_shop_menu_unknown_shop_raises(catalog) -> None:
    with pytest.raises(NotFoundError, match="店铺不存在"):
        catalog.shop_menu("999999")


def test_stock_lines_include_off_sale_and_quantity(factory, catalog, session_of) -> None:
    """商家库存页包含下架菜，库存为 0 也展示（REQ-005）。"""
    merchant, _, _ = _merchant_with_shop(factory, stock=7)
    off = factory.dish(merchant.shop_id, name="下架但备货", is_on_sale=False)
    factory.stock(merchant.shop_id, off.dish_id, quantity=4)

    lines = catalog.stock_lines(session_of(merchant))

    by_id = {line.dish.dish_id: line for line in lines}
    assert by_id[off.dish_id].quantity == 4
    assert by_id[off.dish_id].on_sale is False


def test_stock_lines_stock_date_follows_requested_day(
    factory, catalog, session_of, clock
) -> None:
    """库存页标题日期跟随查询日，而不是系统 today（回归：StockLine.on_date）。"""
    merchant, _, _ = _merchant_with_shop(factory)
    lines = catalog.stock_lines(session_of(merchant), on=clock.now().date())
    assert lines[0].stock_date == clock.now().date()


def test_create_dish_persists_and_logs(factory, catalog, session_of, logs) -> None:
    """商家新增菜品：归属当前店铺、去除首尾空白、写操作日志（REQ-004）。"""
    merchant, shop, _ = _merchant_with_shop(factory)

    dish = catalog.create_dish(
        session_of(merchant), "  酸梅汤  ", 800, category="饮品"
    )

    assert dish.dish_id
    assert dish.shop_id == shop.shop_id
    assert dish.name == "酸梅汤"
    assert dish.price_cents == 800
    assert dish.category == "饮品"
    assert any(log.action == "新增菜品" for log in logs.search())


def test_create_dish_requires_permission(factory, catalog, session_of) -> None:
    customer = factory.user(Role.CUSTOMER)
    with pytest.raises(PermissionDeniedError):
        catalog.create_dish(session_of(customer), "越权菜", 1000)


@pytest.mark.parametrize(
    ("name", "price_cents", "message"),
    [
        ("   ", 1000, "菜品名称不能为空"),
        ("正常菜", 0, "菜品价格必须大于 0"),
        ("正常菜", -100, "菜品价格必须大于 0"),
    ],
)
def test_create_dish_validates_input(
    factory, catalog, session_of, name, price_cents, message
) -> None:
    merchant, _, _ = _merchant_with_shop(factory)
    with pytest.raises(ValidationError, match=message):
        catalog.create_dish(session_of(merchant), name, price_cents)


def test_update_dish_price_and_name(factory, catalog, session_of) -> None:
    """改价只影响后续下单（价格快照在订单里，见 order 测试）。"""
    merchant, _, dish = _merchant_with_shop(factory, price_cents=2500)

    updated = catalog.update_dish(
        session_of(merchant), dish.dish_id, name="宫保鸡丁（大份）", price_cents=3200
    )

    assert updated.name == "宫保鸡丁（大份）"
    assert updated.price_cents == 3200
    assert catalog.dish(dish.dish_id).price_cents == 3200


def test_update_dish_rejects_negative_price(factory, catalog, session_of) -> None:
    merchant, _, dish = _merchant_with_shop(factory)
    with pytest.raises(ValidationError, match="新价格必须大于 0"):
        catalog.update_dish(session_of(merchant), dish.dish_id, price_cents=0)


def test_update_dish_other_shop_denied(factory, catalog, session_of) -> None:
    """跨店篡改菜品被拒（REQ-030 越权防护）。"""
    merchant, _, _ = _merchant_with_shop(factory)
    other_merchant, _, other_dish = _merchant_with_shop(factory)

    with pytest.raises(PermissionDeniedError, match="只能维护自己店铺的菜品"):
        catalog.update_dish(
            session_of(merchant), other_dish.dish_id, price_cents=1000
        )
    assert other_merchant.shop_id != merchant.shop_id


def test_set_on_sale_toggles_menu_and_stock_lines(
    factory, catalog, session_of
) -> None:
    merchant, _, dish = _merchant_with_shop(factory)
    session = session_of(merchant)

    catalog.set_on_sale(session, dish.dish_id, False)
    assert catalog.shop_menu(merchant.shop_id).stock_of(dish.dish_id) == 10
    assert dish.dish_id not in {
        item.dish_id for item in catalog.shop_menu(merchant.shop_id).dishes
    }
    assert dish.dish_id in {
        line.dish.dish_id for line in catalog.stock_lines(session)
    }

    catalog.set_on_sale(session, dish.dish_id, True)
    assert dish.dish_id in {
        item.dish_id for item in catalog.shop_menu(merchant.shop_id).dishes
    }


def test_set_stock_to_zero_and_negative_rejected(
    factory, catalog, session_of
) -> None:
    """库存可归零（售罄），但不能为负（REQ-005）。"""
    merchant, _, dish = _merchant_with_shop(factory, stock=2)

    assert catalog.set_stock(session_of(merchant), dish.dish_id, 0) == 0
    assert catalog.shop_menu(merchant.shop_id).stock_of(dish.dish_id) == 0
    with pytest.raises(ValidationError, match="库存不能为负数"):
        catalog.set_stock(session_of(merchant), dish.dish_id, -1)


def test_top_up_stock_adds_on_current(factory, catalog, session_of) -> None:
    """补货在原库存上累加，而不是覆盖。"""
    merchant, _, dish = _merchant_with_shop(factory, stock=2)

    assert catalog.top_up_stock(session_of(merchant), dish.dish_id, 3) == 5
    assert catalog.shop_menu(merchant.shop_id).stock_of(dish.dish_id) == 5
    with pytest.raises(ValidationError, match="补货数量必须大于 0"):
        catalog.top_up_stock(session_of(merchant), dish.dish_id, 0)


def test_set_shop_open_and_my_shop(factory, catalog, session_of) -> None:
    """休息开关持久化；my_shop 返回当前商家店铺（REQ-003）。"""
    merchant, shop, _ = _merchant_with_shop(factory)
    session = session_of(merchant)

    assert catalog.my_shop(session).shop_id == shop.shop_id
    catalog.set_shop_open(session, False)

    assert catalog.my_shop(session).is_open is False
    # 休息状态会被购物车/订单服务读取并阻断下单（见 cart_order 测试）


def test_my_shop_requires_bound_merchant(factory, catalog, session_of) -> None:
    """未绑定店铺的商家账号给出明确错误，而不是空指针。"""
    merchant = factory.user(Role.MERCHANT)
    with pytest.raises(NotFoundError, match="尚未绑定店铺"):
        catalog.my_shop(session_of(merchant))


def test_dish_unknown_raises(catalog) -> None:
    with pytest.raises(NotFoundError, match="菜品不存在"):
        catalog.dish("999999")
