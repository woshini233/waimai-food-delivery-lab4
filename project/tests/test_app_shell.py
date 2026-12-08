"""应用外壳（登录窗 ↔ 主窗）的冒烟测试。

这类缺陷不会被「只构造页面」的测试发现：``_AppShell.start()`` 是真正的启动
路径，一旦调用了不存在的登录窗方法，双击运行就会立刻崩。这里用离屏模式
覆盖「启动 → 登录进主窗 → 退出回登录」三条路径。
"""

from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402  pylint: disable=wrong-import-position
from PyQt5.QtWidgets import QApplication  # noqa: E402  pylint: disable=wrong-import-position

from waimai.app import _AppShell  # noqa: E402  pylint: disable=wrong-import-position
from waimai.data.database import Database  # noqa: E402  pylint: disable=wrong-import-position
from waimai.infra.clock import FakeClock  # noqa: E402  pylint: disable=wrong-import-position
from waimai.services.container import AppServices  # noqa: E402  pylint: disable=wrong-import-position


@pytest.fixture(scope="module")
def qapp() -> QApplication:
    """整个模块共用一个 QApplication（Qt 不允许重复创建）。"""
    app = QApplication.instance() or QApplication([])
    return app  # type: ignore[return-value]


@pytest.fixture()
def shell() -> _AppShell:
    """内存库 + 演示数据的外壳实例。"""
    services = AppServices(database=Database.in_memory(), clock=FakeClock())
    assert services.seed_demo() is True
    return _AppShell(services)


def test_start_shows_login_window(qapp: QApplication, shell: _AppShell) -> None:
    """启动后登录窗可见；重复启动不抛异常（clear_inputs 必须存在）。"""
    shell.start()
    qapp.processEvents()
    assert shell.login_window.isVisible()

    shell.start()
    qapp.processEvents()
    assert shell.login_window.isVisible()


def test_login_then_logout_returns_to_login(qapp: QApplication, shell: _AppShell) -> None:
    """登录成功后应构建主窗；退出登录应销毁主窗并回到登录窗。"""
    shell.start()
    session = shell.services.auth.login("13600000001", "Passw0rd")

    shell._on_logged_in(session)  # pylint: disable=protected-access
    qapp.processEvents()
    assert shell.main_window is not None
    assert not shell.login_window.isVisible()

    shell._on_logout()  # pylint: disable=protected-access
    qapp.processEvents()
    assert shell.main_window is None
    assert shell.login_window.isVisible()
