"""商家订单工作台（对应实验二界面 3）：按状态处理订单、改价、退款审批。

页面只读 ``services`` 的数据与视图，所有状态变更都交给 ``OrderFlowService`` /
``OrderService``，本页不直接改订单对象。按钮显隐由
``flow.allowed_events(order, session)`` 决定，避免把状态机规则抄进界面。
"""

from __future__ import annotations

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QDialog,
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QTabBar,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from waimai.domain.entities import Order, Session
from waimai.domain.enums import OrderEvent, OrderStatus
from waimai.domain.errors import WaimaiError
from waimai.services.views import OrderDetail

from .. import theme
from ..widgets import (
    Card,
    EmptyState,
    FormRow,
    PageHeader,
    StatusBadge,
    ask_text,
    clear_layout,
    clear_table,
    confirm,
    fit_table_height,
    format_money,
    format_time,
    make_button,
    make_cell,
    make_table,
    set_column_widths,
    toast,
)

#: 页签标题与状态过滤条件；None 表示全部。
TABS: list[tuple[str, tuple[OrderStatus, ...] | None]] = [
    ("待接单", (OrderStatus.PAID_WAITING_ACCEPT,)),
    ("制作中", (OrderStatus.ACCEPTED_COOKING,)),
    ("待配送", (OrderStatus.READY_TO_DISPATCH,)),
    ("退款售后", None),
    ("全部", None),
]

#: 售后页签内允许展示的状态（申请退款后可能停留的状态）。
AFTERSALE_STATUSES = {
    OrderStatus.ACCEPTED_COOKING,
    OrderStatus.READY_TO_DISPATCH,
    OrderStatus.DISPATCHING,
    OrderStatus.DELIVERED,
    OrderStatus.REFUNDING,
}


class PriceChangeDialog(QDialog):
    """改价对话框：只允许「已支付待接单」订单，顾客确认后生效（REQ-015）。"""

    def __init__(self, payable_cents: int, parent: QWidget | None = None) -> None:
        """按当前应付金额初始化。"""
        super().__init__(parent)
        self.setWindowTitle("申请改价")
        self.setMinimumWidth(420)
        layout = QVBoxLayout(self)
        margins = (theme.SPACING_XL,) * 4
        layout.setContentsMargins(*margins)
        layout.setSpacing(theme.SPACING_MD)

        hint = QLabel(
            f"当前应付 {format_money(payable_cents)}。改价需顾客确认："
            "涨价补差、降价原路退。"
        )
        hint.setWordWrap(True)
        hint.setObjectName(theme.OBJECT_CAPTION)
        layout.addWidget(hint)

        self._amount = QDoubleSpinBox()
        self._amount.setRange(0.01, 99999.0)
        self._amount.setDecimals(2)
        self._amount.setValue(payable_cents / 100)
        self._amount.setSuffix(" 元")
        self._reason = QLineEdit()
        self._reason.setPlaceholderText("例如：菜品临时涨价 / 份量调整")
        layout.addWidget(FormRow("新的应付金额", self._amount))
        layout.addWidget(FormRow("改价原因", self._reason))

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = make_button("取消", "outline", small=True)
        cancel.clicked.connect(self.reject)
        submit = make_button("提交改价", "primary", small=True)
        submit.clicked.connect(self._on_submit)
        buttons.addWidget(cancel)
        buttons.addWidget(submit)
        layout.addLayout(buttons)

    def _on_submit(self) -> None:
        """校验后关闭对话框。"""
        if not self._reason.text().strip():
            toast(self, "请填写改价原因", "error")
            return
        self.accept()

    def values(self) -> tuple[int, str]:
        """返回（新应付金额分，原因）。"""
        return int(round(self._amount.value() * 100)), self._reason.text().strip()


class MerchantWorkbenchPage(QWidget):
    """商家订单工作台：左侧订单列表，右侧订单详情与操作。"""

    def __init__(self, services: object, session: Session) -> None:
        super().__init__()
        self._services = services
        self._session = session
        self._tab_index = 0
        self._orders: list[Order] = []
        self._selected: Order | None = None
        self._detail: OrderDetail | None = None
        self._table: QTableWidget
        self._tab_bar: QTabBar
        self._detail_body: QVBoxLayout
        self._build_ui()
        self.refresh()

    # ------------------------------------------------------------------
    # 布局
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        """标题 + 页签 + 左列表右详情。"""
        self.setObjectName(theme.OBJECT_PAGE)
        layout = QVBoxLayout(self)
        margin = theme.PAGE_MARGIN
        layout.setContentsMargins(margin, margin, margin, margin)
        layout.setSpacing(theme.SPACING_LG)

        header = PageHeader(
            "订单工作台", "接单、制作完成与退款审批；待配送订单会自动进入骑手抢单池"
        )
        refresh = make_button("刷新", "outline", small=True)
        refresh.clicked.connect(self.refresh)
        header.add_action(refresh)
        layout.addWidget(header)

        self._tab_bar = QTabBar()
        self._tab_bar.setDrawBase(False)
        for title, _statuses in TABS:
            self._tab_bar.addTab(title)
        self._tab_bar.currentChanged.connect(self._on_tab_changed)
        layout.addWidget(self._tab_bar)

        body = QHBoxLayout()
        body.setSpacing(theme.SPACING_LG)
        self._table = make_table(["订单号", "顾客", "金额", "状态", "下单时间"])
        set_column_widths(self._table, [215, 80, 90, 105, None])
        self._table.itemSelectionChanged.connect(self._on_selection_changed)
        self._table.doubleClicked.connect(self._on_selection_changed)
        body.addWidget(self._table, 7)

        detail_card = Card()
        self._detail_body = detail_card.body()
        body.addWidget(detail_card, 4)
        layout.addLayout(body, 1)
        self._render_placeholder()

    def _render_placeholder(self) -> None:
        """右侧空态。"""
        self._clear_detail()
        self._detail_body.addWidget(
            EmptyState("选择左侧订单查看详情", "按钮仅在该状态允许时出现")
        )

    def _clear_detail(self) -> None:
        """清空右侧详情内容。"""
        clear_layout(self._detail_body)

    # ------------------------------------------------------------------
    # 数据
    # ------------------------------------------------------------------

    def refresh(self) -> None:
        """按当前页签重新加载订单列表。"""
        try:
            self._orders = self._load_orders()
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        self._fill_table()

    def _load_orders(self) -> list[Order]:
        """退款售后页签合并「退款申请日志」与「退款中订单」。"""
        title, statuses = TABS[self._tab_index]
        if statuses is not None:
            return self._services.order.shop_orders(self._session, list(statuses))
        if title != "退款售后":
            return self._services.order.shop_orders(self._session)
        return self._load_aftersale_orders()

    def _load_aftersale_orders(self) -> list[Order]:
        """退款售后：申请退款日志中的订单 + 退款中的订单。"""
        orders = self._services.order.shop_orders(self._session)
        by_id = {order.order_id: order for order in orders}
        picked: dict[str, Order] = {}
        try:
            logs = self._services.report.operation_logs(
                self._session, action="申请退款", limit=200
            )
        except WaimaiError:
            logs = []
        for log in logs:
            order = by_id.get(log.target_id)
            if order is not None and order.status in AFTERSALE_STATUSES:
                picked[order.order_id] = order
        for order in orders:
            if order.status is OrderStatus.REFUNDING:
                picked[order.order_id] = order
        return list(picked.values())

    def _fill_table(self) -> None:
        """渲染订单表格。"""
        table = self._table
        clear_table(table)
        for row, order in enumerate(self._orders):
            table.insertRow(row)
            table.setItem(row, 0, make_cell(order.order_id))
            table.setItem(row, 1, make_cell(self._customer_label(order)))
            table.setItem(
                row,
                2,
                make_cell(
                    format_money(order.payable_cents),
                    align=Qt.AlignRight | Qt.AlignVCenter,
                ),
            )
            table.setCellWidget(row, 3, self._status_cell(order))
            table.setItem(row, 4, make_cell(format_time(order.created_at)))
        if self._orders:
            table.selectRow(0)
        else:
            self._render_placeholder()

    @staticmethod
    def _customer_label(order: Order) -> str:
        """商家端拿不到顾客姓名，展示脱敏编号（不裸奔完整 user_id）。"""
        tail = str(order.customer_id)[-4:]
        return f"顾客#{tail}"

    @staticmethod
    def _status_cell(order: Order) -> QWidget:
        """状态徽标单元格。"""
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(4, 0, 4, 0)
        row.addWidget(StatusBadge(order.status.value))
        row.addStretch(1)
        return holder

    # ------------------------------------------------------------------
    # 详情与操作
    # ------------------------------------------------------------------

    def _on_tab_changed(self, index: int) -> None:
        """切换页签时重载列表。"""
        self._tab_index = index
        self._selected = None
        self._detail = None
        self.refresh()

    def _on_selection_changed(self) -> None:
        """选中行后加载订单详情。"""
        row = self._table.currentRow()
        if not 0 <= row < len(self._orders):
            return
        order = self._orders[row]
        try:
            self._detail = self._services.order.detail(self._session, order.order_id)
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        self._selected = self._detail.order
        self._render_detail()

    def _render_detail(self) -> None:
        """右侧详情：基本信息 + 明细 + 备注 + 操作按钮。"""
        if self._detail is None or self._selected is None:
            return
        order = self._selected
        self._clear_detail()

        head = QHBoxLayout()
        head.addWidget(QLabel(order.order_id))
        head.addStretch(1)
        head.addWidget(StatusBadge(order.status.value))
        self._detail_body.addLayout(head)

        info = QLabel(
            f"下单 {format_time(order.created_at)} · {self._customer_label(order)}\n"
            f"地址：{order.delivery_address}\n备注：{order.remark or '无'}"
        )
        info.setWordWrap(True)
        info.setObjectName(theme.OBJECT_MUTED)
        self._detail_body.addWidget(info)
        self._detail_body.addWidget(self._items_table(order))

        fees = QLabel(
            f"商品 {format_money(order.goods_total_cents)} · "
            f"配送 {format_money(order.delivery_fee_cents)} · "
            f"打包 {format_money(order.packing_fee_cents)}\n"
            f"实付 {format_money(order.payable_cents)}"
        )
        fees.setWordWrap(True)
        self._detail_body.addWidget(fees)
        self._detail_body.addLayout(self._build_actions(order))
        self._detail_body.addStretch(1)

    @staticmethod
    def _items_table(order: Order) -> QTableWidget:
        """订单明细表（价格快照）。"""
        table = make_table(["菜品", "单价", "数量", "小计"])
        table.setRowCount(len(order.items))
        for row, item in enumerate(order.items):
            table.setItem(row, 0, make_cell(item.dish_name_snapshot))
            table.setItem(
                row,
                1,
                make_cell(
                    format_money(item.unit_price_cents_snapshot),
                    align=Qt.AlignRight | Qt.AlignVCenter,
                ),
            )
            table.setItem(row, 2, make_cell(str(item.qty)))
            table.setItem(
                row,
                3,
                make_cell(
                    format_money(item.subtotal_cents),
                    align=Qt.AlignRight | Qt.AlignVCenter,
                ),
            )
        set_column_widths(table, [None, 75, 55, 80])
        fit_table_height(table, len(order.items))
        return table

    def _build_actions(self, order: Order) -> QHBoxLayout:
        """按状态与权限生成操作按钮（来源：allowed_events）。"""
        row = QHBoxLayout()
        row.addStretch(1)
        events = set(self._services.flow.allowed_events(order, self._session))
        if OrderEvent.ACCEPT in events:
            row.addWidget(self._action("接单", "primary", self._on_accept))
        if OrderEvent.REJECT in events:
            row.addWidget(self._action("拒单", "danger", self._on_reject))
        if OrderEvent.MARK_MANUFACTURED in events:
            row.addWidget(self._action("标记制作完成", "primary", self._on_manufactured))
        if order.can_change_price():
            row.addWidget(self._action("申请改价", "outline", self._on_price_change))
        if order.can_request_refund():
            row.addWidget(self._action("同意退款", "danger", self._on_approve_refund))
        return row

    def _action(self, text: str, kind: str, slot) -> QWidget:
        """构造绑定当前订单的操作按钮。"""
        button = make_button(text, kind, small=True)
        button.clicked.connect(slot)
        return button

    # ---- 动作 ----

    def _on_accept(self) -> None:
        """接单。"""
        self._run(
            lambda: self._services.order.accept(self._session, self._order_id()),
            "已接单",
        )

    def _on_manufactured(self) -> None:
        """标记制作完成，订单进入待配送。"""
        self._run(
            lambda: self._services.order.mark_manufactured(
                self._session, self._order_id()
            ),
            "已标记制作完成，骑手可抢单",
        )

    def _on_reject(self) -> None:
        """拒单必须填写原因（REQ-016）。"""
        reason = ask_text(self, "拒单原因", "请填写拒单原因（必填）", multiline=True)
        if not reason:
            return
        self._run(
            lambda: self._services.order.reject(
                self._session, self._order_id(), reason
            ),
            "已拒单并全额退款",
        )

    def _on_price_change(self) -> None:
        """改价：仅已支付待接单，需顾客确认。"""
        if self._selected is None:
            return
        dialog = PriceChangeDialog(self._selected.payable_cents, self)
        if dialog.exec_() != QDialog.Accepted:
            return
        cents, reason = dialog.values()
        self._run(
            lambda: self._services.order.request_price_change(
                self._session, self._order_id(), cents, reason
            ),
            "改价申请已提交，等待顾客确认",
        )

    def _on_approve_refund(self) -> None:
        """同意退款申请。"""
        if not confirm(
            self,
            "同意退款",
            "确认同意该订单退款？通过后进入「退款中」，库存按是否已制作完成处理。",
            ok_text="同意退款",
            danger=True,
        ):
            return
        self._run(
            lambda: self._services.aftersale.approve_refund(
                self._session, self._order_id(), "商家同意退款申请"
            ),
            "已同意退款，等待平台确认到账",
        )

    def _order_id(self) -> str:
        """当前选中订单号。"""
        return self._selected.order_id if self._selected is not None else ""

    def _run(self, action, success: str) -> None:
        """执行动作：异常提示、成功 toast 并刷新。"""
        try:
            action()
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        toast(self.window(), success, "success")
        self.refresh()
