"""顾客「我的订单」列表页（对应实验二界面 2 的入口）。

只做筛选与跳转：具体状态时间线与操作按钮在订单详情页完成，
避免列表行内按钮过多导致误点。双击一行或点「查看详情」进入详情。
"""

from __future__ import annotations

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QTabBar,
    QVBoxLayout,
    QWidget,
)

from waimai.domain.entities import Session
from waimai.domain.enums import OrderStatus
from waimai.domain.errors import WaimaiError

from .. import theme
from ..widgets import (
    StatusBadge,
    PageHeader,
    format_money,
    format_short_time,
    make_button,
    make_cell,
    make_table,
    set_column_widths,
    toast,
)

#: 顶部筛选页签：(显示名, 状态集合)；状态集合为空表示「全部」。
STATUS_TABS: list[tuple[str, tuple[OrderStatus, ...]]] = [
    ("全部", ()),
    ("待支付", (OrderStatus.PENDING_PAYMENT,)),
    (
        "进行中",
        (
            OrderStatus.PAID_WAITING_ACCEPT,
            OrderStatus.ACCEPTED_COOKING,
            OrderStatus.READY_TO_DISPATCH,
            OrderStatus.DISPATCHING,
            OrderStatus.DELIVERED,
        ),
    ),
    ("已完成", (OrderStatus.COMPLETED,)),
    ("已取消/退款", (OrderStatus.CANCELLED, OrderStatus.REFUNDING, OrderStatus.REFUNDED)),
]


class CustomerOrdersPage(QWidget):
    """顾客订单列表：状态页签 + 表格 + 查看详情。"""

    order_selected = pyqtSignal(str)
    checkout_requested = pyqtSignal()

    def __init__(self, services: object, session: Session) -> None:
        super().__init__()
        self._services = services
        self._session = session
        self._orders: list[object] = []
        self._build_ui()
        self.refresh()

    # ------------------------------------------------------------------
    # 布局
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        """标题、状态页签、订单表格与空态提示。"""
        self.setObjectName(theme.OBJECT_PAGE)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(
            theme.PAGE_MARGIN, theme.PAGE_MARGIN, theme.PAGE_MARGIN, theme.PAGE_MARGIN
        )
        layout.setSpacing(theme.SPACING_LG)

        header = PageHeader("我的订单", "查看订单进度、售后与评价")
        refresh_button = make_button("刷新", "outline", small=True)
        refresh_button.clicked.connect(self.refresh)
        header.add_action(refresh_button)
        order_button = make_button("去点餐", "primary", small=True)
        order_button.clicked.connect(self.checkout_requested.emit)
        header.add_action(order_button)
        layout.addWidget(header)

        self._tabs = QTabBar()
        self._tabs.setDrawBase(False)
        for label, _statuses in STATUS_TABS:
            self._tabs.addTab(label)
        self._tabs.currentChanged.connect(lambda _index: self.refresh())
        layout.addWidget(self._tabs)

        self._table = make_table(["订单号", "店铺", "商品", "实付金额", "状态", "下单时间", "操作"])
        set_column_widths(self._table, [170, 120, None, 100, 110, 130, 90])
        self._table.doubleClicked.connect(lambda _index: self._emit_selected())
        layout.addWidget(self._table, 1)

        self._empty_hint = QLabel("还没有符合条件的订单")
        self._empty_hint.setObjectName(theme.OBJECT_EMPTY_HINT)
        self._empty_hint.setAlignment(Qt.AlignCenter)
        self._empty_hint.setVisible(False)
        layout.addWidget(self._empty_hint)

    # ------------------------------------------------------------------
    # 数据
    # ------------------------------------------------------------------

    def refresh(self) -> None:
        """按当前页签拉取订单并重建表格。"""
        statuses = self._current_statuses()
        try:
            self._orders = self._services.order.customer_orders(
                self._session, list(statuses) if statuses else None
            )
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        self._render()

    def _current_statuses(self) -> tuple[OrderStatus, ...]:
        """当前页签对应的状态集合。"""
        index = self._tabs.currentIndex()
        if 0 <= index < len(STATUS_TABS):
            return STATUS_TABS[index][1]
        return ()

    def _render(self) -> None:
        """渲染订单行：商品摘要、状态徽标与查看按钮。"""
        table = self._table
        table.setRowCount(0)
        for row, order in enumerate(self._orders):
            table.insertRow(row)
            table.setItem(row, 0, make_cell(order.order_id))
            table.setItem(row, 1, make_cell(order.shop_name_snapshot))
            table.setItem(row, 2, make_cell(self._items_summary(order)))
            table.setItem(row, 3, make_cell(format_money(order.payable_cents)))
            badge = StatusBadge(order.status.value)
            wrapper = QWidget()
            wrapper_layout = QHBoxLayout(wrapper)
            wrapper_layout.setContentsMargins(0, 0, 0, 0)
            wrapper_layout.addWidget(badge)
            wrapper_layout.addStretch(1)
            table.setCellWidget(row, 4, wrapper)
            table.setItem(row, 5, make_cell(format_short_time(order.created_at)))
            button = make_button("查看详情", "link", small=True)
            button.clicked.connect(
                lambda _checked=False, order_id=order.order_id: self.order_selected.emit(
                    order_id
                )
            )
            table.setCellWidget(row, 6, button)
        self._empty_hint.setVisible(not self._orders)
        self._table.setVisible(bool(self._orders))

    @staticmethod
    def _items_summary(order: object) -> str:
        """「小炒肉 ×2 等 3 件」形式的商品摘要。"""
        items = getattr(order, "items", []) or []
        if not items:
            return "—"
        first = items[0]
        total = sum(item.qty for item in items)
        return f"{first.dish_name_snapshot} ×{first.qty} 等 {total} 件"

    def _emit_selected(self) -> None:
        """双击行时打开详情。"""
        row = self._table.currentRow()
        if 0 <= row < len(self._orders):
            order = self._orders[row]
            self.order_selected.emit(order.order_id)
