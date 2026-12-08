"""登录 / 顾客注册 / 首登改密窗口（REQ-001、REQ-002、REQ-030）。

四类用户统一用「手机号 + 密码」登录，登录成功由主窗口按 ``Session.role``
路由到对应工作台；管理员开通的账号 ``must_change_password=True`` 时，必须先
在第三个页面改密，改密成功才把会话交给主程序。所有异常都在本窗口内被
``except WaimaiError`` 捕获并展示 ``exc.message``，不向用户暴露堆栈。
"""

from __future__ import annotations

import logging
import sqlite3

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from waimai.domain.entities import Session
from waimai.domain.errors import WaimaiError

from . import theme
from .widgets import Card, FormRow, make_button

LOGGER = logging.getLogger(__name__)

#: 密码规则提示（与 ``domain.rules.PASSWORD_PATTERN`` 的文案保持一致）。
PASSWORD_HINT = "密码需 8~32 位，且同时包含字母和数字"


class LoginWindow(QDialog):
    """登录窗口：登录 / 注册 / 修改初始密码三个页面共用一个 QStackedWidget。"""

    #: 登录（或注册、改密）成功后发出，携带 :class:`waimai.domain.entities.Session`。
    logged_in = pyqtSignal(object)

    def __init__(self, services: object, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._services = services
        self._session: Session | None = None
        self.setWindowTitle("外卖点餐与配送系统 · 登录")
        self.setMinimumSize(460, 620)
        self.resize(460, 620)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(48, 36, 48, 36)
        self._stack = QStackedWidget(self)
        self._stack.addWidget(self._build_login_page())
        self._stack.addWidget(self._build_register_page())
        self._stack.addWidget(self._build_change_page())
        outer.addWidget(self._stack)
        self._phone.setFocus()

    # ------------------------------------------------------------------
    # 页面构建
    # ------------------------------------------------------------------

    def _build_login_page(self) -> QWidget:
        """登录页：手机号 + 密码 + 登录按钮 + 注册入口。"""
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme.SPACING_LG)

        brand = QLabel("外卖点餐与配送系统")
        brand.setObjectName(theme.OBJECT_TITLE)
        brand.setAlignment(Qt.AlignCenter)
        subtitle = QLabel("软件工程实验三 · 桌面端演示")
        subtitle.setObjectName(theme.OBJECT_CAPTION)
        subtitle.setAlignment(Qt.AlignCenter)
        layout.addWidget(brand)
        layout.addWidget(subtitle)
        layout.addSpacing(theme.SPACING_XL)

        card = Card()
        self._phone = QLineEdit()
        self._phone.setPlaceholderText("请输入 11 位手机号")
        self._phone.setMaxLength(11)
        self._password = QLineEdit()
        self._password.setPlaceholderText("请输入密码")
        self._password.setEchoMode(QLineEdit.Password)
        self._password.returnPressed.connect(self._on_login)
        phone_row = FormRow("手机号", self._phone)
        password_row = FormRow("密码", self._password)
        card.body().addWidget(phone_row)
        card.body().addWidget(password_row)
        self._login_error = self._error_label()
        card.body().addWidget(self._login_error)

        login_button = make_button("登 录", "primary")
        login_button.clicked.connect(self._on_login)
        card.body().addWidget(login_button)

        links = QHBoxLayout()
        register_link = make_button("注册顾客账号", "link", small=True)
        register_link.clicked.connect(lambda: self._stack.setCurrentIndex(1))
        links.addStretch(1)
        links.addWidget(register_link)
        links.addStretch(1)
        card.body().addLayout(links)
        layout.addWidget(card)

        tip = QLabel("顾客可自助注册；商家、配送员、平台管理员账号由管理员开通。")
        tip.setObjectName(theme.OBJECT_CAPTION)
        tip.setWordWrap(True)
        layout.addWidget(tip)
        layout.addStretch(1)
        return page

    def _build_register_page(self) -> QWidget:
        """注册页：顾客自助注册（成功即登录）。"""
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme.SPACING_LG)
        title = QLabel("注册顾客账号")
        title.setObjectName(theme.OBJECT_TITLE)
        layout.addWidget(title)

        card = Card()
        self._reg_name = QLineEdit()
        self._reg_name.setPlaceholderText("例如：邓同学")
        self._reg_phone = QLineEdit()
        self._reg_phone.setPlaceholderText("11 位手机号")
        self._reg_phone.setMaxLength(11)
        self._reg_password = QLineEdit()
        self._reg_password.setPlaceholderText(PASSWORD_HINT)
        self._reg_password.setEchoMode(QLineEdit.Password)
        self._reg_confirm = QLineEdit()
        self._reg_confirm.setPlaceholderText("再次输入密码")
        self._reg_confirm.setEchoMode(QLineEdit.Password)
        self._reg_address = QLineEdit()
        self._reg_address.setPlaceholderText("例如：南京大学仙林校区 3 栋 512 室")

        rows = [
            FormRow("姓名", self._reg_name),
            FormRow("手机号", self._reg_phone),
            FormRow("密码", self._reg_password, PASSWORD_HINT),
            FormRow("确认密码", self._reg_confirm),
            FormRow("收货地址", self._reg_address),
        ]
        for row in rows:
            card.body().addWidget(row)
        self._register_error = self._error_label()
        card.body().addWidget(self._register_error)

        submit = make_button("注册并登录", "primary")
        submit.clicked.connect(self._on_register)
        card.body().addWidget(submit)
        back = make_button("返回登录", "link", small=True)
        back.clicked.connect(lambda: self._stack.setCurrentIndex(0))
        card.body().addWidget(back, 0, Qt.AlignCenter)
        layout.addWidget(card)
        layout.addStretch(1)
        return page

    def _build_change_page(self) -> QWidget:
        """首登改密页：强制修改初始密码后才能进入工作台。"""
        page = QWidget()
        layout = QVBoxLayout(page)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme.SPACING_LG)
        title = QLabel("修改初始密码")
        title.setObjectName(theme.OBJECT_TITLE)
        caption = QLabel("首次登录必须修改管理员下发的初始密码，修改后才能继续操作。")
        caption.setObjectName(theme.OBJECT_CAPTION)
        caption.setWordWrap(True)
        layout.addWidget(title)
        layout.addWidget(caption)

        card = Card()
        self._old_password = QLineEdit()
        self._old_password.setPlaceholderText("初始密码")
        self._old_password.setEchoMode(QLineEdit.Password)
        self._new_password = QLineEdit()
        self._new_password.setPlaceholderText(PASSWORD_HINT)
        self._new_password.setEchoMode(QLineEdit.Password)
        self._new_confirm = QLineEdit()
        self._new_confirm.setPlaceholderText("再次输入新密码")
        self._new_confirm.setEchoMode(QLineEdit.Password)
        rows = [
            FormRow("初始密码", self._old_password),
            FormRow("新密码", self._new_password, PASSWORD_HINT),
            FormRow("确认新密码", self._new_confirm),
        ]
        for row in rows:
            card.body().addWidget(row)
        self._change_error = self._error_label()
        card.body().addWidget(self._change_error)

        submit = make_button("保存并进入系统", "primary")
        submit.clicked.connect(self._on_change_password)
        card.body().addWidget(submit)
        cancel = make_button("返回登录", "link", small=True)
        cancel.clicked.connect(self._back_to_login)
        card.body().addWidget(cancel, 0, Qt.AlignCenter)
        layout.addWidget(card)
        layout.addStretch(1)
        return page

    # ------------------------------------------------------------------
    # 事件处理
    # ------------------------------------------------------------------

    def _on_login(self) -> None:
        """校验输入并调用 ``services.auth.login``。"""
        phone = self._phone.text().strip()
        password = self._password.text()
        if not phone or not password:
            self._show_error(self._login_error, "请输入手机号和密码")
            return
        try:
            session = self._services.auth.login(phone, password)
        except WaimaiError as exc:
            self._show_error(self._login_error, exc.message)
            return
        except sqlite3.Error as exc:  # pragma: no cover - 需要真实库锁/DLL 异常
            self._handle_db_error(self._login_error, exc)
            return
        self._login_error.setVisible(False)
        if session.must_change_password:
            self._session = session
            self._old_password.clear()
            self._new_password.clear()
            self._new_confirm.clear()
            self._change_error.setVisible(False)
            self._stack.setCurrentIndex(2)
            self._old_password.setFocus()
            return
        self._finish(session)

    def _on_register(self) -> None:
        """顾客注册：先做本地一致性校验，再交给 ``register_customer``。"""
        name = self._reg_name.text().strip()
        phone = self._reg_phone.text().strip()
        password = self._reg_password.text()
        confirm = self._reg_confirm.text()
        address = self._reg_address.text().strip()
        if not name:
            self._show_error(self._register_error, "请填写姓名")
            return
        if not phone:
            self._show_error(self._register_error, "请填写手机号")
            return
        if password != confirm:
            self._show_error(self._register_error, "两次输入的密码不一致")
            return
        if not address:
            self._show_error(self._register_error, "请填写默认收货地址")
            return
        try:
            session = self._services.auth.register_customer(
                phone, password, name, address
            )
        except WaimaiError as exc:
            self._show_error(self._register_error, exc.message)
            return
        except sqlite3.Error as exc:  # pragma: no cover - 需要真实库锁/DLL 异常
            self._handle_db_error(self._register_error, exc)
            return
        self._finish(session)

    def _on_change_password(self) -> None:
        """首登改密：旧密码 + 新密码 + 确认，成功后进入工作台。"""
        session = self._session
        if session is None:  # pragma: no cover - 只有从登录页跳转才会到这里
            self._back_to_login()
            return
        old = self._old_password.text()
        new = self._new_password.text()
        confirm = self._new_confirm.text()
        if not old or not new:
            self._show_error(self._change_error, "请填写初始密码与新密码")
            return
        if new != confirm:
            self._show_error(self._change_error, "两次输入的新密码不一致")
            return
        try:
            updated = self._services.auth.change_password(session, old, new)
        except WaimaiError as exc:
            self._show_error(self._change_error, exc.message)
            return
        except sqlite3.Error as exc:  # pragma: no cover - 需要真实库锁/DLL 异常
            self._handle_db_error(self._change_error, exc)
            return
        self._finish(updated)

    def _back_to_login(self) -> None:
        """放弃改密，回登录页（会话不落地，避免半登录状态）。"""
        self._session = None
        self._password.clear()
        self._login_error.setVisible(False)
        self._stack.setCurrentIndex(0)
        self._phone.setFocus()

    def clear_inputs(self) -> None:
        """退出登录后回到登录页并清空敏感输入（密码、错误提示）。"""
        self._session = None
        self._password.clear()
        self._old_password.clear()
        self._new_password.clear()
        self._new_confirm.clear()
        for label in (self._login_error, self._register_error, self._change_error):
            label.setVisible(False)
        self._stack.setCurrentIndex(0)
        self._phone.setFocus()

    def _finish(self, session: Session) -> None:
        """登录完成：清空密码输入并发信号，由外层关闭窗口、打开主界面。"""
        self._session = session
        self._password.clear()
        self._reg_password.clear()
        self._reg_confirm.clear()
        self._new_password.clear()
        self._new_confirm.clear()
        self._old_password.clear()
        self.logged_in.emit(session)
        self.accept()

    # ------------------------------------------------------------------
    # 小工具
    # ------------------------------------------------------------------

    @staticmethod
    def _error_label() -> QLabel:
        """红色错误文案标签，默认隐藏。"""
        label = QLabel("")
        label.setStyleSheet(f"color: {theme.DANGER}; font-size: 12px;")
        label.setWordWrap(True)
        label.setVisible(False)
        return label

    @staticmethod
    def _show_error(label: QLabel, message: str) -> None:
        """显示错误信息（REQ-032：提示具体原因，而不是只提示「失败」）。"""
        label.setText(message)
        label.setVisible(True)

    def _handle_db_error(self, label: QLabel, exc: sqlite3.Error) -> None:
        """数据库层异常兜底：记录日志并提示，绝不让它逃出 Qt 槽。

        ``sqlite3`` 的约束/锁异常不属于 :class:`WaimaiError`，未被捕获时会从槽函数
        冒到 PyQt 的异常钩子，轻则窗口失去响应、重则进程被 qFatal 终止——这正是
        「注册填完信息就卡死」的现场。领域层已用 :func:`validate_phone` 与查重把
        常见违规挡在写库之前，这里只处理真正的外部故障（库被别的进程锁住、磁盘
        异常等）。
        """
        LOGGER.exception("数据库操作失败", exc_info=exc)
        self._show_error(label, "数据库繁忙或数据异常，请稍后重试")
