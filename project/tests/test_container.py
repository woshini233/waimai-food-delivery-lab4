"""应用装配测试（M7 支撑，container）。

覆盖 AppServices 默认装配、seed_demo 首次/重复/半成品自愈、演示账号登录，
以及 close() 停止调度器并关闭数据库。
"""

from __future__ import annotations

from datetime import datetime

import pytest

from waimai.domain.entities import Admin
from waimai.domain.enums import Role
from waimai.infra.clock import FakeClock
from waimai.infra.security import hash_password
from waimai.services.container import AppServices
from waimai.data.database import Database

START = datetime(2026, 1, 1, 10, 0, 0)
PASSWORD = "Passw0rd"


@pytest.fixture()
def app():
    services = AppServices(database=Database.in_memory(), clock=FakeClock(START))
    yield services
    services.close()


def test_app_wires_all_services(app: AppServices) -> None:
    assert app.db.scalar("SELECT COUNT(*) FROM users") == 0
    assert app.auth is not None
    assert app.flow is not None
    assert app.catalog is not None
    assert app.cart is not None
    assert app.order is not None
    assert app.dispatch is not None
    assert app.aftersale is not None
    assert app.report is not None
    assert app.config is not None
    assert app.scheduler is not None
    assert app.pay.describe()


def test_seed_demo_populates_and_is_idempotent(app: AppServices) -> None:
    assert app.seed_demo() is True
    assert app.db.scalar("SELECT COUNT(*) FROM users") == 7
    assert app.db.scalar("SELECT COUNT(*) FROM orders") == 7
    assert app.db.scalar("SELECT COUNT(*) FROM shops") == 2
    assert app.db.scalar("SELECT COUNT(*) FROM dishes") == 10

    assert app.seed_demo() is False
    assert app.db.scalar("SELECT COUNT(*) FROM users") == 7


def test_seed_demo_login_and_dashboard(app: AppServices) -> None:
    assert app.seed_demo() is True

    session = app.auth.login("13900000000", PASSWORD)
    assert session.role is Role.ADMIN
    dashboard = app.report.platform_dashboard(session)
    assert dashboard["orders"] == 7
    assert dashboard["users"] == 7
    assert dashboard["shops"] == 2


def test_seed_demo_repairs_half_state(factory, db, clock) -> None:
    """库里只剩演示管理员和店铺时，seed_demo 清场重播。"""
    services = AppServices(database=db, clock=clock, initialize=False)
    with db.transaction():
        admin_id = services.users.create(
            Admin(
                user_id="",
                phone="13900000000",
                name="半成品管理员",
                password_hash=hash_password(PASSWORD),
                created_at=clock.now(),
            ),
            hash_password(PASSWORD),
        )
    factory.shop(admin_id)

    assert services.seed_demo() is True
    assert db.scalar("SELECT COUNT(*) FROM users") == 7
    assert db.scalar("SELECT COUNT(*) FROM orders") == 7
    assert db.scalar("SELECT COUNT(*) FROM users WHERE display_name = '半成品管理员'") == 0


def test_close_stops_scheduler() -> None:
    services = AppServices(database=Database.in_memory(), clock=FakeClock(START))

    services.close()

    assert services.scheduler._timer is None
