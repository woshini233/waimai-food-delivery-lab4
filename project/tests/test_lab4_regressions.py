"""实验四「缺陷修复」回归测试（D2 / D3 / D5 / D8 / D11）。

每个用例对应审计清单里的一个真实缺陷，要求「修复前失败、修复后通过」：

* D2 ``catalog_service``：重名菜品曾把 ``sqlite3.IntegrityError`` 抛到服务边界外；
* D3 ``daily_summary``：营业额曾把已退款/退款中/待支付订单也算进去；
* D5 ``cart_service``：加购后菜品被下架，结算仍能下单成功；
* D8 ``dispatch_service``：并发抢/派同一单时第二个请求会撞唯一约束；
* D11 ``order_service``：并发重复 ``request_no`` 下单会撞 ``orders.request_no``。

并发类用例用 ``threading.Barrier`` 把「检查」与「写入」之间的窗口放大，
不依赖调度运气；断言里同时检查异常类型、写入行数与库存/购物车状态。
"""

from __future__ import annotations

import threading
from datetime import datetime
from types import SimpleNamespace

import pytest

from waimai.domain.enums import OrderStatus, Role
from waimai.domain.errors import ValidationError

ADDRESS = "南京市栖霞区仙林大道 163 号"


def _scene(factory, *, stock: int = 10) -> SimpleNamespace:
    """商家 + 店铺 + 一道菜 + 当日库存。"""
    merchant = factory.user(Role.MERCHANT)
    shop = factory.shop(merchant.user_id)
    dish = factory.dish(shop.shop_id, name="宫保鸡丁", price_cents=2500)
    factory.stock(shop.shop_id, dish.dish_id, quantity=stock)
    return SimpleNamespace(
        merchant=factory.users.by_id(merchant.user_id), shop=shop, dish=dish
    )


def _ready_order(factory, customer, shop, dish):
    """构造并落库一张「待配送」订单（与 test_services_dispatch 的 _ready 一致）。"""
    order = factory.order(
        customer.user_id,
        shop.shop_id,
        status=OrderStatus.READY_TO_DISPATCH,
        items=[(dish, 1)],
        shop_name=shop.name,
    )
    order.manufactured_at = factory.clock.now()
    order.dispatch_ready_at = factory.clock.now()
    return factory.save_order(order)


def _run_threads(targets: list) -> list[tuple[str, str]]:
    """并发执行多个无参函数，收集 (异常类型或 'ok', 描述) 结果。"""
    results: list[tuple[str, str]] = []
    lock = threading.Lock()

    def wrap(func) -> None:
        try:
            kind, detail = func()
        except Exception as exc:  # noqa: BLE001 - 用例需要区分异常类型
            kind, detail = type(exc).__name__, str(exc)
        with lock:
            results.append((kind, detail))

    threads = [threading.Thread(target=wrap, args=(target,)) for target in targets]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=10)
    assert not any(thread.is_alive() for thread in threads), "并发用例超时"
    return results


# ---------------------------------------------------------------------------
# D2：重名菜品必须得到 ValidationError，而不是 sqlite3.IntegrityError
# ---------------------------------------------------------------------------


def test_create_duplicate_dish_name_raises_validation_error(
    factory, catalog, session_of
) -> None:
    """同名（含首尾空格归一后同名）菜品再次创建应被服务层拦截。"""
    scene = _scene(factory)
    session = session_of(scene.merchant)

    with pytest.raises(ValidationError, match="已存在"):
        catalog.create_dish(session, " 宫保鸡丁 ", 2600, "热菜")

    names = [dish.name for dish in catalog.shop_menu(scene.shop.shop_id).dishes]
    assert names == ["宫保鸡丁"]


def test_update_dish_rename_to_existing_name_raises_validation_error(
    factory, catalog, session_of
) -> None:
    """把菜改名成同店已有菜名应被拒绝，原名保持不变。"""
    scene = _scene(factory)
    other = factory.dish(scene.shop.shop_id, name="牛肉面", price_cents=1800)
    session = session_of(scene.merchant)

    with pytest.raises(ValidationError, match="已存在"):
        catalog.update_dish(session, other.dish_id, name="宫保鸡丁")

    assert catalog.dish(other.dish_id).name == "牛肉面"


def test_same_dish_name_allowed_in_other_shop(factory, catalog, session_of) -> None:
    """不同店铺可以有同名菜（唯一约束的作用域是店铺内）。"""
    _ = _scene(factory)
    other_merchant = factory.user(Role.MERCHANT)
    factory.shop(other_merchant.user_id, name="另一家店")

    created = catalog.create_dish(session_of(other_merchant), "宫保鸡丁", 2600)

    assert created.name == "宫保鸡丁"


# ---------------------------------------------------------------------------
# D8：并发抢单只能有一个赢家，输家得到 BusinessRuleError
# ---------------------------------------------------------------------------


def test_grab_race_only_one_courier_wins(factory, dispatch_svc, session_of, db) -> None:
    """两名骑手同时抢同一单：一人成功，另一人普通业务异常，记录只有一条。"""
    scene = _scene(factory)
    customer = factory.user(Role.CUSTOMER)
    order = _ready_order(factory, customer, scene.shop, scene.dish)
    couriers = [
        factory.user(Role.COURIER, online=True),
        factory.user(Role.COURIER, online=True),
    ]

    barrier = threading.Barrier(2)
    original = dispatch_svc._ensure_grabbable

    def gated(order_obj):
        original(order_obj)
        barrier.wait(timeout=5)

    dispatch_svc._ensure_grabbable = gated  # type: ignore[method-assign]

    def attempt(courier):
        def run():
            grabbed = dispatch_svc.grab(session_of(courier), order.order_id)
            return "ok", grabbed.courier_id or ""

        return run

    results = _run_threads([attempt(courier) for courier in couriers])

    assert sorted(kind for kind, _ in results) == ["BusinessRuleError", "ok"], results
    assert db.scalar("SELECT COUNT(*) FROM delivery_records") == 1
    stored = factory.orders.by_id(order.order_id)
    assert stored is not None
    assert stored.courier_id in {courier.user_id for courier in couriers}


# ---------------------------------------------------------------------------
# D11：并发重复 request_no 下单必须幂等（返回同一单，库存只扣一次）
# ---------------------------------------------------------------------------


def test_place_order_idempotent_under_concurrency(
    factory, order_svc, cart_svc, session_of, db
) -> None:
    """两个线程用同一 request_no 下单：都成功且拿到同一订单，库存只扣一次。"""
    scene = _scene(factory, stock=10)
    customer = factory.user(Role.CUSTOMER)
    cart_svc.add(customer.user_id, scene.dish.dish_id, 2)
    session = session_of(customer)

    real = factory.orders.by_request_no
    barrier = threading.Barrier(2)
    counter = {"calls": 0}
    lock = threading.Lock()

    def gated(request_no: str):
        with lock:
            counter["calls"] += 1
            first_two = counter["calls"] <= 2
        if first_two:
            barrier.wait(timeout=5)
        return real(request_no)

    factory.orders.by_request_no = gated  # type: ignore[method-assign]

    def attempt():
        def run():
            order = order_svc.place_order(session, "REQ-RACE-0001", ADDRESS)
            return "ok", order.order_id

        return run

    results = _run_threads([attempt(), attempt()])

    assert [kind for kind, _ in results] == ["ok", "ok"], results
    assert results[0][1] == results[1][1]
    assert db.scalar("SELECT COUNT(*) FROM orders") == 1
    stock = factory.stocks.get(
        scene.shop.shop_id, scene.dish.dish_id, factory.clock.now().date()
    )
    assert stock is not None and stock.qty == 8
    assert factory.carts.load(customer.user_id).items == []


# ---------------------------------------------------------------------------
# D3：商家看板营业额只累计已完成订单（与平台 GMV 口径一致）
# ---------------------------------------------------------------------------


def test_shop_dashboard_revenue_only_counts_completed_orders(
    factory, report_svc, session_of
) -> None:
    """已退款/退款中/待支付不再计入营业额，但单量口径仍排除已取消。

    ``ReportService`` 的「今日」取自真实墙钟（未注入 Clock），因此这里把
    订单时间戳打成 ``datetime.now()``，确保落在当日趋势桶内。
    """
    scene = _scene(factory)
    customer = factory.user(Role.CUSTOMER)
    now = datetime.now()
    cases = [
        (OrderStatus.COMPLETED, 1400),
        (OrderStatus.REFUNDED, 2400),
        (OrderStatus.REFUNDING, 3400),
        (OrderStatus.PENDING_PAYMENT, 4400),
    ]
    for status, payable in cases:
        order = factory.order(
            customer.user_id,
            scene.shop.shop_id,
            status=status,
            items=[(scene.dish, 1)],
            payable_cents=payable,
            created_at=now,
        )
        if status is OrderStatus.COMPLETED:
            order.completed_at = now
        factory.save_order(order)

    dashboard = report_svc.shop_dashboard(session_of(scene.merchant))
    assert dashboard["today_orders"] == 4
    assert dashboard["today_revenue_cents"] == 1400
    assert dashboard["avg_order_cents"] == 350

    admin = factory.user(Role.ADMIN)
    platform = report_svc.platform_dashboard(session_of(admin))
    assert platform["gmv_cents"] == 1400


# ---------------------------------------------------------------------------
# D5：加购后菜品被下架，结算预览与下单都必须拦截
# ---------------------------------------------------------------------------


def test_place_order_rejects_dish_taken_off_sale(
    factory, cart_svc, catalog, order_svc, session_of, db
) -> None:
    """购物车里的菜在结算前被商家下架：下单失败、不扣库存、购物车保留。"""
    scene = _scene(factory)
    customer = factory.user(Role.CUSTOMER)
    cart_svc.add(customer.user_id, scene.dish.dish_id, 1)
    catalog.set_on_sale(session_of(scene.merchant), scene.dish.dish_id, False)

    view = cart_svc.view(customer.user_id)
    assert any("已下架" in warning for warning in view.warnings)

    with pytest.raises(ValidationError, match="已下架"):
        order_svc.place_order(session_of(customer), "REQ-D5-0001", ADDRESS)

    assert db.scalar("SELECT COUNT(*) FROM orders") == 0
    assert len(factory.carts.load(customer.user_id).items) == 1
    stock = factory.stocks.get(
        scene.shop.shop_id, scene.dish.dish_id, factory.clock.now().date()
    )
    assert stock is not None and stock.qty == 10
