"""配送员工作台：抢单池 + 我的在途订单。

取餐动作与抢单合并：``dispatch.grab`` 成功后订单直接进入配送中（即已取餐），
骑手完成送达后点击「已送达」，异常情况上报失败原因。
"""

from __future__ import annotations

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QHBoxLayout,
    QLabel,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from waimai.domain.entities import Order, Session
from waimai.domain.errors import WaimaiError

from .. import theme
from ..widgets import (
    Card,
    EmptyState,
    PageHeader,
    StatusBadge,
    ask_text,
    confirm,
    format_money,
    make_button,
    make_cell,
    make_table,
    set_column_widths,
    toast,
)


class CourierWorkbenchPage(QWidget):
    """配送工作台页。"""

    def __init__(self, services: object, session: Session) -> None:
        super().__init__()
        self._services = services
        self._session = session
        self._pool_table: QTableWidget
        self._active_table: QTableWidget
        self._active_count: QLabel
        self._done_count: QLabel
        self._build_ui()

    def _build_ui(self) -> None:
        """构建标题、统计卡与两张订单表。"""
        self.setObjectName(theme.OBJECT_PAGE)
        layout = QVBoxLayout(self)
        margin = theme.PAGE_MARGIN
        layout.setContentsMargins(margin, margin, margin, margin)
        layout.setSpacing(theme.SPACING_LG)

        header = PageHeader("配送工作台", "仙林站 · 抢单与在途配送")
        refresh = make_button("刷新", "outline", small=True)
        refresh.clicked.connect(self.refresh)
        header.add_action(refresh)
        layout.addWidget(header)

        stats = QHBoxLayout()
        stats.setSpacing(theme.SPACING_LG)
        self._active_count = QLabel("0")
        self._done_count = QLabel("0")
        stats.addWidget(self._stat_card("在途订单", self._active_count), 1)
        stats.addWidget(self._stat_card("今日完成", self._done_count), 1)
        layout.addLayout(stats)

        pool_card = Card()
        pool_card.body().addWidget(self._caption("附近待抢（抢单成功即视为已取餐）"))
        self._pool_table = make_table(["订单号", "店铺", "送达地址", "金额", "操作"])
        set_column_widths(self._pool_table, [215, 110, None, 90, 90])
        pool_card.body().addWidget(self._pool_table)
        layout.addWidget(pool_card, 1)

        active_card = Card()
        active_card.body().addWidget(self._caption("我的在途"))
        self._active_table = make_table(["订单号", "店铺", "送达地址", "状态", "操作"])
        set_column_widths(self._active_table, [215, 110, None, 90, 170])
        active_card.body().addWidget(self._active_table)
        layout.addWidget(active_card, 1)

    @staticmethod
    def _caption(text: str) -> QLabel:
        """区块说明。"""
        label = QLabel(text)
        label.setObjectName(theme.OBJECT_CAPTION)
        return label

    @staticmethod
    def _stat_card(caption: str, value: QLabel) -> Card:
        """指标卡。"""
        card = Card()
        name = QLabel(caption)
        name.setObjectName(theme.OBJECT_CAPTION)
        value.setObjectName(theme.OBJECT_TITLE)
        card.body().addWidget(name)
        card.body().addWidget(value)
        return card

    # ------------------------------------------------------------------
    # 数据
    # ------------------------------------------------------------------

    def refresh(self) -> None:
        """拉取抢单池与在途订单。"""
        try:
            pool = list(self._services.dispatch.pool(self._session))
            active = list(self._services.dispatch.my_active(self._session))
            history = list(self._services.dispatch.history(self._session))
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        self._fill_pool(pool)
        self._fill_active(active)
        self._active_count.setText(str(len(active)))
        self._done_count.setText(str(len(history)))

    def _fill_pool(self, orders: list[Order]) -> None:
        """填充抢单池表格。"""
        table = self._pool_table
        table.setRowCount(0)
        for row, order in enumerate(orders):
            table.insertRow(row)
            table.setItem(row, 0, make_cell(order.order_id))
            table.setItem(row, 1, make_cell(order.shop_name_snapshot))
            table.setItem(row, 2, make_cell(order.delivery_address))
            table.setItem(
                row,
                3,
                make_cell(
                    format_money(order.payable_cents),
                    align=Qt.AlignRight | Qt.AlignVCenter,
                ),
            )
            button = make_button("抢单", "primary", small=True)
            button.clicked.connect(
                lambda _checked=False, oid=order.order_id: self._on_grab(oid)
            )
            table.setCellWidget(row, 4, button)
        if not orders:
            table.setRowCount(1)
            table.setRowHeight(0, 150)
            table.setSpan(0, 0, 1, 5)
            table.setCellWidget(
                0, 0, EmptyState("暂无待抢订单", "有新的配送单时这里会自动出现")
            )

    def _fill_active(self, orders: list[Order]) -> None:
        """填充在途表格。"""
        table = self._active_table
        table.setRowCount(0)
        for row, order in enumerate(orders):
            table.insertRow(row)
            table.setItem(row, 0, make_cell(order.order_id))
            table.setItem(row, 1, make_cell(order.shop_name_snapshot))
            table.setItem(row, 2, make_cell(order.delivery_address))
            holder = QWidget()
            row_layout = QHBoxLayout(holder)
            row_layout.setContentsMargins(0, 0, 0, 0)
            row_layout.addWidget(StatusBadge(order.status.value))
            row_layout.addStretch(1)
            table.setCellWidget(row, 3, holder)
            actions = QWidget()
            action_layout = QHBoxLayout(actions)
            action_layout.setContentsMargins(0, 0, 0, 0)
            action_layout.setSpacing(theme.SPACING_XS)
            done = make_button("已送达", "primary", small=True)
            done.clicked.connect(
                lambda _checked=False, oid=order.order_id: self._on_deliver(oid)
            )
            failed = make_button("上报失败", "linkDanger", small=True)
            failed.clicked.connect(
                lambda _checked=False, oid=order.order_id: self._on_fail(oid)
            )
            action_layout.addWidget(done)
            action_layout.addWidget(failed)
            action_layout.addStretch(1)
            table.setCellWidget(row, 4, actions)
        if not orders:
            table.setRowCount(1)
            table.setRowHeight(0, 150)
            table.setSpan(0, 0, 1, 5)
            table.setCellWidget(0, 0, EmptyState("没有在途订单", "去上方抢单池接一单吧"))

    # ------------------------------------------------------------------
    # 操作
    # ------------------------------------------------------------------

    def _on_grab(self, order_id: str) -> None:
        """抢单。"""
        if not confirm(self.window(), "确认抢单", "抢单后需尽快到店取餐，确认抢下该订单？"):
            return
        try:
            self._services.dispatch.grab(self._session, order_id)
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        toast(self.window(), f"已抢到订单 {order_id}", "success")
        self.refresh()

    def _on_deliver(self, order_id: str) -> None:
        """标记送达。"""
        if not confirm(
            self.window(), "确认送达", "请确认已把餐品交到顾客手中。", ok_text="已送达"
        ):
            return
        try:
            self._services.dispatch.deliver(self._session, order_id)
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        toast(self.window(), "已标记送达，等待顾客确认收货", "success")
        self.refresh()

    def _on_fail(self, order_id: str) -> None:
        """上报配送失败，需填写原因。"""
        reason = ask_text(
            self.window(), "上报配送失败", "请说明失败原因（如地址异常、联系不上顾客）"
        )
        if not reason:
            return
        try:
            self._services.dispatch.report_failure(self._session, order_id, reason)
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        toast(self.window(), "已上报配送失败，平台将介入核实", "success")
        self.refresh()
