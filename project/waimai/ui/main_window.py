"""主窗口：按角色装配导航与页面，统一负责页面切换与刷新。

页面约定 ``__init__(services, session)`` + ``refresh()``；切换到某页时主窗调用
其 ``refresh()``，页面内部不直接访问数据库，只通过 ``services`` 调用服务层。
"""

from __future__ import annotations

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QMainWindow,
    QListWidget,
    QListWidgetItem,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)

from waimai.domain.entities import Session
from waimai.domain.enums import Role
from waimai.domain.errors import WaimaiError

from . import theme
from .pages.admin_accounts import AdminAccountsPage
from .pages.admin_config import AdminConfigPage
from .pages.admin_disputes import AdminDisputesPage
from .pages.admin_logs import AdminLogsPage
from .pages.courier_workbench import CourierWorkbenchPage
from .pages.customer_aftersale import CustomerAftersalePage
from .pages.customer_cart import CustomerCartPage
from .pages.customer_home import CustomerHomePage
from .pages.customer_order_detail import CustomerOrderDetailPage, ReviewDialog
from .pages.customer_orders import CustomerOrdersPage
from .pages.merchant_dishes import MerchantDishesPage
from .pages.merchant_shop import MerchantShopPage
from .pages.merchant_stats import MerchantStatsPage
from .pages.merchant_workbench import MerchantWorkbenchPage
from .widgets import make_button, toast

ROLE_TITLES: dict[Role, str] = {
    Role.CUSTOMER: "顾客端",
    Role.MERCHANT: "商家端",
    Role.COURIER: "配送员端",
    Role.ADMIN: "平台管理端",
}

#: 角色 → [(页面 key, 导航标题, 页面类)]；导航标题为空表示只入栈、不出现在左侧。
ROLE_PAGES: dict[Role, list[tuple[str, str, type]]] = {
    Role.CUSTOMER: [
        ("home", "点餐", CustomerHomePage),
        ("orders", "我的订单", CustomerOrdersPage),
        ("cart", "", CustomerCartPage),
        ("detail", "", CustomerOrderDetailPage),
        ("aftersale", "", CustomerAftersalePage),
    ],
    Role.MERCHANT: [
        ("merchant.workbench", "订单工作台", MerchantWorkbenchPage),
        ("merchant.dishes", "菜品与库存", MerchantDishesPage),
        ("merchant.stats", "营业统计", MerchantStatsPage),
        ("merchant.shop", "店铺设置", MerchantShopPage),
    ],
    Role.COURIER: [
        ("courier.workbench", "配送工作台", CourierWorkbenchPage),
    ],
    Role.ADMIN: [
        ("admin.accounts", "账号管理", AdminAccountsPage),
        ("admin.disputes", "纠纷处理", AdminDisputesPage),
        ("admin.config", "系统参数", AdminConfigPage),
        ("admin.logs", "操作日志", AdminLogsPage),
    ],
}


class MainWindow(QMainWindow):
    """四端共用的主窗口外壳。"""

    logout_requested = pyqtSignal()

    def __init__(self, services: object, session: Session) -> None:
        super().__init__()
        self._services = services
        self._session = session
        self._pages: dict[str, QWidget] = {}
        self._nav: QListWidget
        self._stack: QStackedWidget
        self._build_shell()
        self._build_role_pages()
        if self._nav.count():
            self._nav.setCurrentRow(0)

    # ------------------------------------------------------------------
    # 外壳
    # ------------------------------------------------------------------

    def _build_shell(self) -> None:
        """左侧导航 + 顶栏 + 内容栈。"""
        title = ROLE_TITLES.get(self._session.role, "工作台")
        self.setWindowTitle(f"外卖点餐与配送系统 — {title}")
        self.resize(1360, 860)
        self.setMinimumSize(1120, 720)

        central = QWidget()
        central.setObjectName(theme.OBJECT_PAGE)
        row = QHBoxLayout(central)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)

        self._nav = QListWidget()
        self._nav.setObjectName(theme.OBJECT_NAV)
        self._nav.setFixedWidth(theme.NAV_WIDTH)
        self._nav.setFocusPolicy(Qt.NoFocus)
        self._nav.currentRowChanged.connect(self._on_nav_changed)
        row.addWidget(self._nav)

        column = QVBoxLayout()
        column.setContentsMargins(0, 0, 0, 0)
        column.setSpacing(0)
        column.addWidget(self._build_topbar())
        self._stack = QStackedWidget()
        column.addWidget(self._stack, 1)
        row.addLayout(column, 1)
        self.setCentralWidget(central)

    def _build_topbar(self) -> QWidget:
        """品牌、角色与退出登录。"""
        topbar = QWidget()
        topbar.setObjectName(theme.OBJECT_TOPBAR)
        topbar.setFixedHeight(theme.TOPBAR_HEIGHT)
        layout = QHBoxLayout(topbar)
        layout.setContentsMargins(theme.PAGE_MARGIN, 0, theme.PAGE_MARGIN, 0)
        layout.setSpacing(theme.SPACING_MD)

        brand = QLabel("外卖点餐与配送系统")
        brand.setObjectName(theme.OBJECT_SUBTITLE)
        role = QLabel(ROLE_TITLES.get(self._session.role, ""))
        role.setObjectName(theme.OBJECT_CAPTION)
        layout.addWidget(brand)
        layout.addWidget(role)
        layout.addStretch(1)
        user = QLabel(f"{self._session.name}（{self._session.role.value}）")
        user.setObjectName(theme.OBJECT_MUTED)
        layout.addWidget(user)
        logout = make_button("退出登录", "link", small=True)
        logout.clicked.connect(self.logout_requested.emit)
        layout.addWidget(logout)
        return topbar

    # ------------------------------------------------------------------
    # 页面注册
    # ------------------------------------------------------------------

    def _build_role_pages(self) -> None:
        """按 ROLE_PAGES 注册当前角色的全部页面并接线。"""
        for key, nav_label, page_class in ROLE_PAGES.get(self._session.role, []):
            page = page_class(self._services, self._session)
            self._add_page(key, page, nav_label)
        self._wire_pages()

    def _add_page(self, key: str, page: QWidget, nav_label: str = "") -> None:
        """把页面加入栈，可选地加导航项。"""
        if key in self._pages:
            return
        self._pages[key] = page
        self._stack.addWidget(page)
        if nav_label:
            item = QListWidgetItem(nav_label)
            item.setData(Qt.UserRole, key)
            self._nav.addItem(item)

    def _wire_pages(self) -> None:
        """连接各端页面之间的跳转信号（管理端与配送员端无跨页跳转）。"""
        if self._session.role is Role.CUSTOMER:
            self._wire_customer()
        elif self._session.role is Role.MERCHANT:
            self._wire_merchant()

    def _wire_customer(self) -> None:
        """顾客端：点餐 → 购物车 → 订单 → 详情 → 售后。"""
        home = self._pages["home"]
        cart = self._pages["cart"]
        orders = self._pages["orders"]
        detail = self._pages["detail"]
        aftersale = self._pages["aftersale"]
        home.checkout_requested.connect(lambda: self.switch("cart"))
        cart.back_requested.connect(lambda: self.switch("home"))
        cart.order_placed.connect(self._on_order_placed)
        orders.order_selected.connect(self._open_detail)
        orders.checkout_requested.connect(lambda: self.switch("home"))
        detail.back_requested.connect(self._back_to_orders)
        detail.aftersale_requested.connect(self._open_aftersale)
        detail.review_requested.connect(self._open_review)
        aftersale.back_requested.connect(self._back_to_detail)
        aftersale.order_changed.connect(self._refresh_orders)

    def _wire_merchant(self) -> None:
        """商家端：工作台操作后同步刷新统计页。"""
        workbench = self._pages.get("merchant.workbench")
        changed = getattr(workbench, "data_changed", None)
        if changed is not None:
            changed.connect(self._refresh_merchant_side)

    def _refresh_merchant_side(self) -> None:
        """商家工作台产生状态变化后，统计页随之刷新。"""
        stats = self._pages.get("merchant.stats")
        if stats is not None:
            self._refresh_page(stats)

    # ------------------------------------------------------------------
    # 切换与刷新
    # ------------------------------------------------------------------

    def switch(self, key: str) -> None:
        """切换到指定页面并刷新。"""
        page = self._pages.get(key)
        if page is None:
            return
        self._stack.setCurrentWidget(page)
        self._sync_nav(key)
        self._refresh_page(page)

    def refresh_current(self) -> None:
        """刷新当前页面。"""
        page = self._stack.currentWidget()
        if page is not None:
            self._refresh_page(page)

    def _refresh_page(self, page: QWidget) -> None:
        """调用页面的 refresh()，业务异常统一提示。"""
        refresh = getattr(page, "refresh", None)
        if not callable(refresh):
            return
        try:
            refresh()
        except WaimaiError as exc:
            toast(self, exc.message, "error")

    def _sync_nav(self, key: str) -> None:
        """让左侧导航选中当前页面；无导航项的页面取消选中。"""
        self._nav.blockSignals(True)
        for row in range(self._nav.count()):
            item = self._nav.item(row)
            if item is not None and item.data(Qt.UserRole) == key:
                self._nav.setCurrentRow(row)
                self._nav.blockSignals(False)
                return
        self._nav.clearSelection()
        self._nav.setCurrentRow(-1)
        self._nav.blockSignals(False)

    def _on_nav_changed(self, row: int) -> None:
        """导航点击 → 切页。"""
        item = self._nav.item(row)
        if item is None:
            return
        key = item.data(Qt.UserRole)
        if isinstance(key, str):
            self.switch(key)

    # ------------------------------------------------------------------
    # 顾客端跳转
    # ------------------------------------------------------------------

    def _on_order_placed(self, order: object) -> None:
        """下单成功后刷新列表并展示详情。"""
        self._refresh_orders()
        order_id = getattr(order, "order_id", "")
        detail = self._pages.get("detail")
        if order_id and detail is not None:
            detail.show_order(order_id)
        self.switch("orders")

    def _open_detail(self, order_id: str) -> None:
        """打开订单详情。"""
        detail = self._pages.get("detail")
        if detail is None:
            return
        detail.show_order(order_id)
        self.switch("detail")

    def _back_to_orders(self) -> None:
        """返回订单列表。"""
        self._refresh_orders()
        self.switch("orders")

    def _open_aftersale(self, order_id: str) -> None:
        """打开售后申请。"""
        aftersale = self._pages.get("aftersale")
        if aftersale is None:
            return
        aftersale.show_order(order_id)
        self.switch("aftersale")

    def _back_to_detail(self) -> None:
        """售后页返回详情。"""
        detail = self._pages.get("detail")
        if detail is not None:
            self._refresh_page(detail)
        self.switch("detail")

    def _open_review(self, order_id: str) -> None:
        """打开评价对话框。"""
        dialog = ReviewDialog(self._services, self._session, order_id, self)
        if dialog.exec_() == dialog.Accepted:
            detail = self._pages.get("detail")
            if detail is not None:
                self._refresh_page(detail)
            self._refresh_orders()

    def _refresh_orders(self) -> None:
        """刷新订单列表页。"""
        orders = self._pages.get("orders")
        if orders is not None:
            self._refresh_page(orders)
