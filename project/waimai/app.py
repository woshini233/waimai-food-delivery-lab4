"""桌面应用入口：``python -m waimai`` 启动登录窗，登录后按角色进入主工作台。"""

from __future__ import annotations

import logging
import sys
from pathlib import Path

from PyQt5.QtWidgets import QApplication, QMessageBox

from .infra.config import AppConfig
from .services.container import AppServices
from .ui.login_window import LoginWindow
from .ui.main_window import MainWindow

LOGGER = logging.getLogger(__name__)
STYLESHEET = Path(__file__).with_name("ui") / "styles" / "app.qss"


def _configure_logging() -> None:
    """日志写标准输出，便于在 VS Code 终端观察调度器与异常。"""
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def _load_stylesheet() -> str:
    """读取 QSS；文件缺失时退回空样式（不影响功能）。"""
    try:
        return STYLESHEET.read_text(encoding="utf-8")
    except OSError:  # pragma: no cover - 打包后路径异常时才触发
        LOGGER.warning("样式表读取失败：%s", STYLESHEET)
        return ""


class _AppShell:  # pylint: disable=too-few-public-methods
    """登录窗与主窗之间的切换（保持单一 QApplication 生命周期）。"""

    def __init__(self, services: AppServices) -> None:
        self.services = services
        self.login_window = LoginWindow(services)
        self.login_window.logged_in.connect(self._on_logged_in)
        self.main_window: MainWindow | None = None

    def start(self) -> None:
        """显示登录窗。"""
        self.login_window.clear_inputs()
        self.login_window.show()

    def _on_logged_in(self, session: object) -> None:
        self.main_window = MainWindow(self.services, session)
        self.main_window.logout_requested.connect(self._on_logout)
        self.main_window.show()
        self.login_window.hide()

    def _on_logout(self) -> None:
        self.services.auth.logout()
        if self.main_window is not None:
            self.main_window.close()
            self.main_window = None
        self.start()


def _install_excepthook() -> None:
    """安装全局异常钩子：未被槽函数捕获的异常先落日志、再弹窗提示。

    PyQt5 默认在槽函数抛异常时调用 ``qFatal``，进程会直接 abort；界面表现就是
    「窗口失去响应/闪退」。装了钩子之后至少能把异常写进终端日志并告诉用户
    这次操作没有生效，而不是让窗口无声卡死。
    """

    def _hook(exc_type, exc_value, exc_tb) -> None:  # pragma: no cover - 兜底路径
        if issubclass(exc_type, KeyboardInterrupt):  # pragma: no cover - 交互中断
            sys.__excepthook__(exc_type, exc_value, exc_tb)
            return
        LOGGER.critical("未捕获异常", exc_info=(exc_type, exc_value, exc_tb))
        try:
            QMessageBox.critical(
                None,
                "操作未完成",
                f"{exc_type.__name__}: {exc_value}\n\n该操作没有生效，可以重试；"
                "若反复出现，请把终端里的日志一并反馈。",
            )
        except Exception:  # pylint: disable=broad-exception-caught
            pass

    sys.excepthook = _hook


def main(argv: list[str] | None = None) -> int:
    """程序入口：构造 QApplication、依赖容器与调度器，然后进入事件循环。"""
    _configure_logging()
    _install_excepthook()
    app = QApplication(argv or sys.argv)
    app.setApplicationName("外卖点餐与配送系统")
    app.setStyleSheet(_load_stylesheet())

    services = AppServices(AppConfig.from_env())
    try:
        if services.seed_demo():
            LOGGER.info("已写入演示数据（账号密码统一 Passw0rd）")
        services.scheduler.start()
    except Exception:  # pylint: disable=broad-exception-caught
        # 顶层兜底：启动阶段任何异常都要走进日志并正常退出，不能让窗口半初始化
        LOGGER.exception("初始化失败")
        services.close()
        return 1

    shell = _AppShell(services)
    shell.start()
    exit_code = app.exec_()
    services.close()
    return exit_code


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
