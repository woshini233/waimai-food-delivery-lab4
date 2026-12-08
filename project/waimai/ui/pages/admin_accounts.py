"""管理端账号管理：新建员工、重置密码、启用停用。

顾客账号由顾客自助注册，这里只做查看；商家 / 配送员 / 管理员账号统一由
平台开通，首登强制改密（服务层 create_staff / reset_password 已内置该逻辑）。
"""

from __future__ import annotations

from PyQt5.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from waimai.domain.entities import Session, Shop, User
from waimai.domain.enums import Role
from waimai.domain.errors import WaimaiError

from .. import theme
from ..widgets import (
    Card,
    EmptyState,
    FormRow,
    PageHeader,
    StatusBadge,
    confirm,
    make_button,
    make_cell,
    make_table,
    set_column_widths,
    toast,
)

CREATE_ROLES = [Role.MERCHANT, Role.COURIER, Role.ADMIN]
ROLE_FILTERS: list[tuple[str, Role | None]] = [
    ("全部角色", None),
    ("顾客", Role.CUSTOMER),
    ("商家", Role.MERCHANT),
    ("配送员", Role.COURIER),
    ("平台管理员", Role.ADMIN),
]
DEFAULT_PASSWORD = "Passw0rd"


class StaffDialog(QDialog):
    """新建员工对话框。"""

    def __init__(self, shops: list[Shop], parent: QWidget | None = None) -> None:
        """构造角色 / 手机号 / 姓名 / 初始密码 / 店铺表单。"""
        super().__init__(parent)
        self.setWindowTitle("新建员工账号")
        self.setMinimumWidth(420)
        self._shops = shops
        self._role = QComboBox()
        for role in CREATE_ROLES:
            self._role.addItem(role.value, role)
        self._phone = QLineEdit()
        self._phone.setPlaceholderText("11 位手机号，用作登录账号")
        self._name = QLineEdit()
        self._password = QLineEdit(DEFAULT_PASSWORD)
        self._shop = QComboBox()
        for index, shop in enumerate(shops):
            self._shop.addItem(shop.name, shop.shop_id)
            if index == 0:
                self._shop.setCurrentIndex(0)
        self._shop.setEnabled(bool(shops))

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(theme.SPACING_MD)
        layout.addWidget(FormRow("角色", self._role))
        layout.addWidget(FormRow("手机号", self._phone))
        layout.addWidget(FormRow("姓名", self._name))
        layout.addWidget(FormRow("初始密码", self._password, "默认 Passw0rd，首登需改密"))
        layout.addWidget(FormRow("所属店铺", self._shop, "仅商家账号需要选择"))
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel | QDialogButtonBox.Ok, self)
        buttons.button(QDialogButtonBox.Ok).setText("创建")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)
        self._role.currentIndexChanged.connect(self._on_role_changed)
        self._on_role_changed(0)

    def _on_role_changed(self, _index: int) -> None:
        """只有商家账号展示店铺选择。"""
        self._shop.setEnabled(self._role.currentData() is Role.MERCHANT and bool(self._shops))

    def values(self) -> tuple[Role, str, str, str, str]:
        """返回 (role, phone, name, password, shop_id)。"""
        role = self._role.currentData()
        shop_id = self._shop.currentData() if role is Role.MERCHANT else ""
        phone = self._phone.text().strip()
        name = self._name.text().strip()
        return role, phone, name, self._password.text(), shop_id


class AdminAccountsPage(QWidget):
    """账号管理页。"""

    def __init__(self, services: object, session: Session) -> None:
        super().__init__()
        self._services = services
        self._session = session
        self._role_filter: QComboBox
        self._keyword: QLineEdit
        self._table: QTableWidget
        self._shops: list[Shop] = []
        self._build_ui()
        self.refresh()

    # ------------------------------------------------------------------
    # 布局
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        """筛选条 + 用户表格。"""
        self.setObjectName(theme.OBJECT_PAGE)
        layout = QVBoxLayout(self)
        margin = theme.PAGE_MARGIN
        layout.setContentsMargins(margin, margin, margin, margin)
        layout.setSpacing(theme.SPACING_LG)

        header = PageHeader("账号管理", "平台开通商家、配送员与管理员账号；顾客账号由顾客自助注册")
        create = make_button("新建员工", "primary", small=True)
        create.clicked.connect(self._on_create)
        header.add_action(create)
        refresh = make_button("刷新", "outline", small=True)
        refresh.clicked.connect(self.refresh)
        header.add_action(refresh)
        layout.addWidget(header)

        card = Card()
        filters = QHBoxLayout()
        filters.setSpacing(theme.SPACING_SM)
        self._role_filter = QComboBox()
        for label, role in ROLE_FILTERS:
            self._role_filter.addItem(label, role)
        self._keyword = QLineEdit()
        self._keyword.setPlaceholderText("搜索手机号 / 姓名")
        self._keyword.textChanged.connect(self.refresh)
        filters.addWidget(self._role_filter)
        filters.addWidget(self._keyword, 1)
        card.body().addLayout(filters)
        self._table = make_table(["手机号", "姓名", "角色", "店铺", "状态", "操作"])
        set_column_widths(self._table, [130, 90, 90, 120, 80, 150])
        card.body().addWidget(self._table)
        layout.addWidget(card, 1)

    # ------------------------------------------------------------------
    # 数据
    # ------------------------------------------------------------------

    def refresh(self) -> None:
        """按角色筛选加载用户列表。"""
        try:
            self._shops = list(self._services.catalog.list_shops())
            role = self._role_filter.currentData()
            users = list(self._services.auth.list_users(self._session, role))
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        keyword = self._keyword.text().strip()
        shop_names = {shop.shop_id: shop.name for shop in self._shops}
        rows = [user for user in users if self._match(user, keyword)]
        self._fill_table(rows, shop_names)

    @staticmethod
    def _match(user: User, keyword: str) -> bool:
        """关键字匹配手机号或姓名。"""
        if not keyword:
            return True
        return keyword in user.phone or keyword in user.name

    def _fill_table(self, users: list[User], shop_names: dict[str, str]) -> None:
        """渲染表格。"""
        table = self._table
        table.setRowCount(0)
        for row, user in enumerate(users):
            table.insertRow(row)
            table.setItem(row, 0, make_cell(user.phone))
            table.setItem(row, 1, make_cell(user.name))
            table.setItem(row, 2, make_cell(user.role.value))
            table.setItem(row, 3, make_cell(shop_names.get(getattr(user, "shop_id", ""), "—")))
            holder = QWidget()
            holder_layout = QHBoxLayout(holder)
            holder_layout.setContentsMargins(0, 0, 0, 0)
            holder_layout.addWidget(StatusBadge("正常" if user.is_active else "已停用"))
            holder_layout.addStretch(1)
            table.setCellWidget(row, 4, holder)
            table.setCellWidget(row, 5, self._actions(user))
        if not users:
            table.setRowCount(1)
            table.setRowHeight(0, 150)
            table.setSpan(0, 0, 1, 6)
            table.setCellWidget(0, 0, EmptyState("没有匹配的账号", "换个角色或关键字再试"))

    def _actions(self, user: User) -> QWidget:
        """每行操作按钮。"""
        holder = QWidget()
        layout = QHBoxLayout(holder)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(theme.SPACING_XS)
        reset = make_button("重置密码", "link", small=True)
        reset.clicked.connect(lambda _checked=False, uid=user.user_id: self._on_reset(uid))
        layout.addWidget(reset)
        if user.user_id != self._session.user_id:
            active = user.is_active
            toggle = make_button(
                "停用" if active else "启用",
                "linkDanger" if active else "link",
                small=True,
            )
            toggle.clicked.connect(
                lambda _checked=False, uid=user.user_id, was_active=active: self._on_toggle(
                    uid, was_active
                )
            )
            layout.addWidget(toggle)
        layout.addStretch(1)
        return holder

    # ------------------------------------------------------------------
    # 操作
    # ------------------------------------------------------------------

    def _on_create(self) -> None:
        """打开新建员工对话框并提交。"""
        dialog = StaffDialog(self._shops, self)
        if dialog.exec_() != QDialog.Accepted:
            return
        role, phone, name, password, shop_id = dialog.values()
        if not phone or not name:
            toast(self.window(), "手机号与姓名不能为空", "error")
            return
        try:
            self._services.auth.create_staff(
                self._session, role, phone, name, password, shop_id
            )
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        toast(self.window(), f"已创建{role.value}账号 {phone}", "success")
        self.refresh()

    def _on_reset(self, user_id: str) -> None:
        """重置密码并弹窗展示初始密码。"""
        if not confirm(self.window(), "重置密码", "将生成新的初始密码，该用户下次登录需修改密码。"):
            return
        try:
            password = self._services.auth.reset_password(self._session, user_id)
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        QMessageBox.information(
            self, "初始密码已重置", f"新的初始密码：{password}\n请转告用户，首次登录必须修改。"
        )

    def _on_toggle(self, user_id: str, current_active: bool) -> None:
        """启用 / 停用账号。"""
        action = "停用" if current_active else "启用"
        if not confirm(self.window(), f"{action}账号", f"确认要{action}该账号吗？"):
            return
        try:
            self._services.auth.set_active(self._session, user_id, not current_active)
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        toast(self.window(), f"账号已{action}", "success")
        self.refresh()
