"""统计报表与日志检索服务测试（M7，REQ-025~028）。

商家看板（今日单量/营业额/客单价、11 状态分布、7 日趋势、热销 Top5）、
平台看板（GMV 只统计已完成订单）、操作日志的数据范围与条数上限。
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from waimai.domain.entities import OperationLog, Session
from waimai.domain.enums import OrderStatus, Role
from waimai.domain.errors import NotFoundError, PermissionDeniedError, ValidationError


def _shop_scene(factory):
    """商家 + 店铺 + 菜 + 顾客。"""
    merchant = factory.user(Role.MERCHANT)
    shop = factory.shop(merchant.user_id)
    dish = factory.dish(shop.shop_id, price_cents=2500)
    factory.stock(shop.shop_id, dish.dish_id, quantity=20)
    customer = factory.user(Role.CUSTOMER)
    return merchant, shop, dish, customer


def _utc_now_as_local() -> datetime:
    """构造一个「映射后落在 UTC 今天」的本地时间，避免测试在 0~8 点漂移。"""
    offset = datetime.now().astimezone().utcoffset() or timedelta(0)
    return datetime.now(timezone.utc).replace(tzinfo=None) + offset


def _today_order(factory, shop, dish, customer, *, status=OrderStatus.COMPLETED, qty=2):
    created = _utc_now_as_local()
    order = factory.order(
        customer.user_id,
        shop.shop_id,
        status=status,
        items=[(dish, qty)],
        shop_name=shop.name,
        created_at=created,
        completed_at=created if status is OrderStatus.COMPLETED else None,
    )
    return factory.save_order(order)


def _append_log(db, logs, *, action: str, shop_id: str = "", order_id: str = "",
                actor_role: Role = Role.CUSTOMER) -> str:
    log = OperationLog(
        log_id="",
        actor_id="1",
        actor_role=actor_role,
        action=action,
        target_type="order",
        target_id=order_id or "OD-1",
        detail="测试日志",
        created_at=datetime.now(),
    )
    with db.transaction():
        return logs.append(log, order_id=order_id, shop_id=shop_id)


# ---------------------------------------------------------------------------
# 商家看板
# ---------------------------------------------------------------------------


def test_shop_dashboard_structure_and_today_numbers(
    factory, report_svc, session_of
) -> None:
    merchant, shop, dish, customer = _shop_scene(factory)
    order = _today_order(factory, shop, dish, customer)

    data = report_svc.shop_dashboard(session_of(merchant))

    assert data["shop_id"] == shop.shop_id
    assert data["shop_name"] == shop.name
    assert data["today_orders"] == 1
    assert data["today_revenue_cents"] == order.payable_cents == 5400
    assert data["avg_order_cents"] == 5400
    assert data["status_counts"][OrderStatus.COMPLETED.value] == 1
    assert len(data["status_counts"]) == 11
    assert data["top_dishes"] == [
        {"name": dish.name, "quantity": 2, "revenue_cents": 5000}
    ]


def test_shop_dashboard_trend_is_seven_zero_filled_days(
    factory, report_svc, session_of
) -> None:
    merchant, shop, dish, customer = _shop_scene(factory)
    _today_order(factory, shop, dish, customer)

    trend = report_svc.shop_dashboard(session_of(merchant))["trend"]

    assert len(trend) == 7
    assert [point["date"] for point in trend] == sorted(
        point["date"] for point in trend
    )
    assert trend[-1]["date"] == datetime.now(timezone.utc).date().isoformat()
    assert trend[-1]["orders"] == 1
    assert all(point["orders"] == 0 for point in trend[:-1])


def test_shop_dashboard_empty_shop(factory, report_svc, session_of) -> None:
    """没有订单/菜品的店铺也返回结构完整、数值为 0 的看板。"""
    merchant = factory.user(Role.MERCHANT)
    shop = factory.shop(merchant.user_id)

    data = report_svc.shop_dashboard(session_of(merchant))

    assert data["shop_id"] == shop.shop_id
    assert data["today_orders"] == 0
    assert data["today_revenue_cents"] == 0
    assert data["avg_order_cents"] == 0
    assert set(data["status_counts"].values()) == {0}
    assert data["top_dishes"] == []


def test_shop_dashboard_requires_bound_shop(
    factory, report_svc, session_of
) -> None:
    merchant = factory.user(Role.MERCHANT)

    with pytest.raises(ValidationError, match="未绑定店铺"):
        report_svc.shop_dashboard(session_of(merchant))


def test_shop_dashboard_missing_shop(factory, report_svc) -> None:
    merchant = factory.user(Role.MERCHANT)
    session = Session(
        user_id=merchant.user_id,
        name=merchant.name,
        role=Role.MERCHANT,
        phone=merchant.phone,
        shop_id="9999",
    )

    with pytest.raises(NotFoundError, match="店铺不存在"):
        report_svc.shop_dashboard(session)


def test_shop_dashboard_customer_denied(factory, report_svc, session_of) -> None:
    _, _, _, customer = _shop_scene(factory)

    with pytest.raises(PermissionDeniedError):
        report_svc.shop_dashboard(session_of(customer))


# ---------------------------------------------------------------------------
# 平台看板
# ---------------------------------------------------------------------------


def test_platform_dashboard_counts_and_gmv(factory, report_svc, session_of) -> None:
    merchant, shop, dish, customer = _shop_scene(factory)
    done = _today_order(factory, shop, dish, customer)
    _today_order(factory, shop, dish, customer, status=OrderStatus.CANCELLED, qty=1)
    admin = factory.user(Role.ADMIN)

    data = report_svc.platform_dashboard(session_of(admin))

    assert data["orders"] == 2
    assert data["shops"] == 1
    assert data["users"] >= 3
    assert data["gmv_cents"] == done.payable_cents
    assert data["status_counts"][OrderStatus.COMPLETED.value] == 1
    assert data["status_counts"][OrderStatus.CANCELLED.value] == 1
    assert len(data["status_counts"]) == 11


def test_platform_dashboard_requires_admin(factory, report_svc, session_of) -> None:
    merchant, _, _, _ = _shop_scene(factory)

    with pytest.raises(PermissionDeniedError):
        report_svc.platform_dashboard(session_of(merchant))


# ---------------------------------------------------------------------------
# 操作日志
# ---------------------------------------------------------------------------


def test_operation_logs_admin_sees_all(factory, report_svc, session_of, logs, db) -> None:
    merchant, shop, dish, customer = _shop_scene(factory)
    _append_log(db, logs, action="创建订单", shop_id=shop.shop_id, actor_role=Role.CUSTOMER)
    _append_log(db, logs, action="商家接单", shop_id=shop.shop_id, actor_role=Role.MERCHANT)
    admin = factory.user(Role.ADMIN)

    rows = report_svc.operation_logs(session_of(admin))

    assert len(rows) == 2
    assert {row.action for row in rows} == {"创建订单", "商家接单"}


def test_operation_logs_merchant_scoped_to_own_shop(
    factory, report_svc, session_of, logs, db
) -> None:
    merchant, shop, dish, customer = _shop_scene(factory)
    other = factory.user(Role.MERCHANT)
    other_shop = factory.shop(other.user_id, name="别家店")
    _append_log(db, logs, action="创建订单", shop_id=shop.shop_id)
    _append_log(db, logs, action="创建订单", shop_id=other_shop.shop_id)

    rows = report_svc.operation_logs(session_of(merchant))

    assert len(rows) == 1
    assert rows[0].action == "创建订单"


def test_operation_logs_filters_and_limit(
    factory, report_svc, session_of, logs, db
) -> None:
    merchant, shop, dish, customer = _shop_scene(factory)
    for action in ("创建订单", "创建订单", "商家接单"):
        _append_log(db, logs, action=action, shop_id=shop.shop_id)
    admin = session_of(factory.user(Role.ADMIN))

    assert len(report_svc.operation_logs(admin, action="接单")) == 1
    assert len(report_svc.operation_logs(admin, limit=0)) == 1
    assert len(report_svc.operation_logs(admin, limit=9999)) == 3
    assert report_svc.operation_logs(admin, target_type="不存在的类型") == []


def test_operation_logs_customer_denied(factory, report_svc, session_of) -> None:
    _, _, _, customer = _shop_scene(factory)

    with pytest.raises(PermissionDeniedError, match="无权查看操作日志"):
        report_svc.operation_logs(session_of(customer))
