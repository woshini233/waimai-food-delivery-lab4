"""顾客售后页：退款申请与处理进度。

售后入口只从订单详情页进入（携带 order_id），页面分两块：
上半部展示当前订单与售后进度时间线，下半部在允许退款时提供申请表单。
是否允许退款完全由状态机与 ``Order.can_request_refund`` 决定。
"""

from __future__ import annotations

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from waimai.domain.entities import Order, Session
from waimai.domain.enums import OrderStatus
from waimai.domain.errors import WaimaiError
from waimai.services.views import OrderDetail

from .. import theme
from ..widgets import (
    Card,
    PageHeader,
    StatusBadge,
    action_label,
    confirm,
    fit_table_height,
    format_money,
    make_button,
    make_cell,
    make_table,
    set_column_widths,
    toast,
)

#: 顾客可选的退款原因（映射到售后服务的 reason 文本）。
REFUND_REASONS = [
    "餐品撒漏/破损",
    "少送、漏送",
    "菜品质量有问题",
    "配送严重超时",
    "其他原因",
]


class CustomerAftersalePage(QWidget):
    """售后申请与进度页。"""

    back_requested = pyqtSignal()
    order_changed = pyqtSignal()

    def __init__(self, services: object, session: Session) -> None:
        super().__init__()
        self._services = services
        self._session = session
        self._order_id = ""
        self._detail: OrderDetail | None = None
        self._build_ui()

    # ------------------------------------------------------------------
    # 布局
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        """进度卡 + 申请表单卡。"""
        self.setObjectName(theme.OBJECT_PAGE)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(
            theme.PAGE_MARGIN, theme.PAGE_MARGIN, theme.PAGE_MARGIN, theme.PAGE_MARGIN
        )
        layout.setSpacing(theme.SPACING_LG)

        self._header = PageHeader("售后与退款", "提交退款申请并跟踪处理进度")
        back_button = make_button("返回订单详情", "outline", small=True)
        back_button.clicked.connect(self.back_requested.emit)
        self._header.add_action(back_button)
        layout.addWidget(self._header)

        self._progress_card = Card(spacing=theme.SPACING_SM)
        progress_title = QLabel("售后进度")
        progress_title.setObjectName(theme.OBJECT_SUBTITLE)
        self._status_row = QHBoxLayout()
        self._status_badge = StatusBadge("")
        self._amount_label = QLabel("")
        self._amount_label.setObjectName(theme.OBJECT_MUTED)
        self._status_row.addWidget(self._status_badge)
        self._status_row.addStretch(1)
        self._status_row.addWidget(self._amount_label)
        self._timeline_table = make_table(["时间", "事件", "说明"])
        self._progress_card.body().addWidget(progress_title)
        self._progress_card.body().addLayout(self._status_row)
        self._progress_card.body().addWidget(self._timeline_table)
        layout.addWidget(self._progress_card, 1)

        self._form_card = Card(spacing=theme.SPACING_SM)
        form_title = QLabel("申请退款")
        form_title.setObjectName(theme.OBJECT_SUBTITLE)
        reason_row = QHBoxLayout()
        reason_caption = QLabel("退款原因")
        reason_caption.setFixedWidth(96)
        self._reason_combo = QComboBox()
        self._reason_combo.addItems(REFUND_REASONS)
        reason_row.addWidget(reason_caption)
        reason_row.addWidget(self._reason_combo, 1)
        detail_row = QHBoxLayout()
        detail_caption = QLabel("问题说明")
        detail_caption.setFixedWidth(96)
        self._detail_edit = QTextEdit()
        self._detail_edit.setPlaceholderText("请补充说明，便于商家与平台核实，例如：送达时汤洒了半盒")
        self._detail_edit.setFixedHeight(96)
        detail_row.addWidget(detail_caption)
        detail_row.addWidget(self._detail_edit, 1)
        self._hint = QLabel("")
        self._hint.setObjectName(theme.OBJECT_CAPTION)
        self._hint.setWordWrap(True)
        self._submit_button = make_button("提交退款申请", "primary")
        self._submit_button.clicked.connect(self._on_submit)
        self._form_card.body().addWidget(form_title)
        self._form_card.body().addLayout(reason_row)
        self._form_card.body().addLayout(detail_row)
        self._form_card.body().addWidget(self._hint)
        self._form_card.body().addWidget(self._submit_button, 0, Qt.AlignRight)
        layout.addWidget(self._form_card)

    # ------------------------------------------------------------------
    # 数据
    # ------------------------------------------------------------------

    def show_order(self, order_id: str) -> None:
        """从订单详情页跳转进来时指定订单。"""
        self._order_id = order_id
        self.refresh()

    def refresh(self) -> None:
        """加载订单与售后时间线，并决定表单是否可用。"""
        if not self._order_id:
            return
        try:
            self._detail = self._services.order.detail(self._session, self._order_id)
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        detail = self._detail
        order = detail.order
        self._status_badge.set_status(order.status.value)
        self._amount_label.setText(
            f"实付 {format_money(order.payable_cents)} · {order.shop_name_snapshot}"
        )
        self._header.subtitle_label.setText(order.order_id)
        self._header.subtitle_label.setVisible(True)
        table = self._timeline_table
        table.setRowCount(0)
        for row, (moment, action, note) in enumerate(detail.timeline):
            table.insertRow(row)
            table.setItem(row, 0, make_cell(moment))
            table.setItem(row, 1, make_cell(action_label(action)))
            table.setItem(row, 2, make_cell(note or "—"))
        set_column_widths(table, [140, 130, None])
        fit_table_height(table, len(detail.timeline))
        self._render_form(order)

    def _render_form(self, order: Order) -> None:
        """只有状态与规则允许时才开放退款申请。"""
        allowed = order.can_request_refund()
        self._form_card.setVisible(allowed)
        if order.status in (OrderStatus.REFUNDING, OrderStatus.REFUNDED):
            self._form_card.setVisible(False)
            self._hint.setText("退款申请已提交，可在上方进度中查看处理节点。")
        elif not allowed:
            self._form_card.setVisible(True)
            self._submit_button.setEnabled(False)
            self._hint.setText("当前订单状态不支持申请退款；如遇配送异常请联系平台客服。")
        else:
            self._submit_button.setEnabled(True)
            self._hint.setText("提交后由商家/平台审核；已制作完成的订单按退款处理，库存不回补。")

    # ------------------------------------------------------------------
    # 动作
    # ------------------------------------------------------------------

    def _on_submit(self) -> None:
        """提交退款申请。"""
        if not self._order_id:
            return
        if not confirm(
            self,
            "提交退款申请",
            "确认提交退款申请？提交后订单进入「退款中」，请等待审核。",
            ok_text="提交申请",
        ):
            return
        reason = self._reason_combo.currentText()
        note = self._detail_edit.toPlainText().strip()
        full_reason = f"{reason}：{note}" if note else reason
        try:
            self._services.aftersale.request_refund(
                self._session, self._order_id, full_reason
            )
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        toast(self.window(), "退款申请已提交，等待审核", "success")
        self._detail_edit.clear()
        self.order_changed.emit()
        self.refresh()
