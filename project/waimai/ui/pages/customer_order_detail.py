"""顾客订单详情与售后页（对应实验二界面 2）。

页面结构：状态卡 → 六节点时间线 → 商品明细 → 订单信息 → 操作按钮。
按钮按「当前状态 + 当前身份可执行事件」显隐，与 REQ-014 状态机一致；
取消/退款等不可逆操作一律先弹确认框。
"""

from __future__ import annotations

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import (
    QComboBox,
    QDialog,
    QHBoxLayout,
    QLabel,
    QLayout,
    QScrollArea,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from waimai.domain.entities import Order, Session
from waimai.domain.enums import OrderStatus, PaymentMethod
from waimai.domain.errors import WaimaiError
from waimai.services.views import OrderDetail

from .. import theme
from ..widgets import (
    Card,
    PageHeader,
    clear_layout,
    confirm,
    fit_table_height,
    format_money,
    format_time,
    make_button,
    make_cell,
    make_table,
    money_label,
    set_column_widths,
    toast,
)

#: 状态副标题：向顾客解释当前发生了什么、下一步是什么。
STATUS_SUBTITLES: dict[OrderStatus, str] = {
    OrderStatus.PENDING_PAYMENT: "待支付，请尽快完成支付；超时未支付将自动取消",
    OrderStatus.PAID_WAITING_ACCEPT: "已支付，等待商家接单；商家 15 分钟内未接单将自动退款",
    OrderStatus.ACCEPTED_COOKING: "商家已接单，正在制作，请耐心等待",
    OrderStatus.READY_TO_DISPATCH: "餐品已出餐，等待骑手取餐配送",
    OrderStatus.DISPATCHING: "骑手正在为您配送，请保持电话畅通",
    OrderStatus.DELIVERED: "已送达，请确认收货；24 小时后将自动完成",
    OrderStatus.COMPLETED: "订单已完成，感谢您的用餐",
    OrderStatus.CANCELLED: "订单已取消，已支付金额将原路退回",
    OrderStatus.REFUNDING: "退款处理中，商家/平台正在审核",
    OrderStatus.REFUNDED: "退款已完成，请留意账户到账通知",
    OrderStatus.DELIVERY_FAILED: "配送失败，平台正在处理，您不会承担损失",
}

#: 时间线每一行的高度（px）；固定值便于精确计算卡片高度。
_TIMELINE_ROW_HEIGHT = 30


class CustomerOrderDetailPage(QWidget):
    """订单详情：时间线 + 明细 + 状态相关操作。"""

    back_requested = pyqtSignal()
    aftersale_requested = pyqtSignal(str)
    review_requested = pyqtSignal(str)

    def __init__(self, services: object, session: Session) -> None:
        super().__init__()
        self._services = services
        self._session = session
        self._order_id = ""
        self._detail: OrderDetail | None = None
        # 时间线整卡替换时会在 _render_timeline 里重新赋值，这里先声明以便 pylint 识别。
        self._timeline_card: Card | None = None
        self._build_ui()

    # ------------------------------------------------------------------
    # 布局
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        """整体滚动区：状态卡、时间线、明细、信息与动作条。"""
        self.setObjectName(theme.OBJECT_PAGE)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(
            theme.PAGE_MARGIN, theme.PAGE_MARGIN, theme.PAGE_MARGIN, theme.PAGE_MARGIN
        )
        outer.setSpacing(theme.SPACING_LG)

        self._header = PageHeader("订单详情", "订单状态与售后")
        back_button = make_button("返回订单列表", "outline", small=True)
        back_button.clicked.connect(self.back_requested.emit)
        self._header.add_action(back_button)
        outer.addWidget(self._header)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        content = QWidget()
        self._content_layout = QVBoxLayout(content)
        self._content_layout.setContentsMargins(0, 0, 0, 0)
        self._content_layout.setSpacing(theme.SPACING_LG)
        # 让内容控件的最小高度跟随布局：动态替换时间线卡片后滚动区才会重新按
        # 真实高度排版，否则卡片会被压扁、六行文字挤在一起
        self._content_layout.setSizeConstraint(QLayout.SetMinAndMaxSize)

        self._status_card = Card(spacing=theme.SPACING_SM)
        status_row = QHBoxLayout()
        status_texts = QVBoxLayout()
        self._status_label = QLabel("—")
        self._status_label.setStyleSheet(
            f"font-size: {theme.FONT_SIZE_XL}px; font-weight: 600;"
        )
        self._status_hint = QLabel("")
        self._status_hint.setWordWrap(True)
        self._status_hint.setObjectName(theme.OBJECT_CAPTION)
        status_texts.addWidget(self._status_label)
        status_texts.addWidget(self._status_hint)
        self._status_amount = money_label("￥0.00")
        status_row.addLayout(status_texts, 1)
        status_row.addWidget(self._status_amount, 0, Qt.AlignTop)
        self._status_card.body().addLayout(status_row)
        self._content_layout.addWidget(self._status_card)

        self._timeline_card = Card(spacing=theme.SPACING_SM)
        self._timeline_title = QLabel("订单进度")
        self._timeline_title.setObjectName(theme.OBJECT_SUBTITLE)
        self._timeline_layout = QVBoxLayout()
        self._timeline_layout.setSpacing(theme.SPACING_SM)
        self._timeline_card.body().addWidget(self._timeline_title)
        self._timeline_card.body().addLayout(self._timeline_layout)
        self._content_layout.addWidget(self._timeline_card)

        self._items_card = Card(spacing=theme.SPACING_SM)
        items_title = QLabel("商品明细")
        items_title.setObjectName(theme.OBJECT_SUBTITLE)
        self._items_table = make_table(["菜品", "单价", "数量", "小计"])
        self._items_table.setMinimumHeight(150)
        self._items_card.body().addWidget(items_title)
        self._items_card.body().addWidget(self._items_table)
        self._content_layout.addWidget(self._items_card)

        self._info_card = Card(spacing=theme.SPACING_SM)
        info_title = QLabel("订单信息")
        info_title.setObjectName(theme.OBJECT_SUBTITLE)
        self._info_layout = QVBoxLayout()
        self._info_layout.setSpacing(theme.SPACING_XS)
        self._info_card.body().addWidget(info_title)
        self._info_card.body().addLayout(self._info_layout)
        self._content_layout.addWidget(self._info_card)

        self._actions_card = Card(spacing=theme.SPACING_SM)
        self._actions_layout = QHBoxLayout()
        self._actions_layout.setSpacing(theme.SPACING_SM)
        self._actions_layout.addStretch(1)
        self._actions_card.body().addLayout(self._actions_layout)
        self._content_layout.addWidget(self._actions_card)

        self._content_layout.addStretch(1)
        scroll.setWidget(content)
        outer.addWidget(scroll, 1)
        self._scroll = scroll

    # ------------------------------------------------------------------
    # 数据
    # ------------------------------------------------------------------

    def show_order(self, order_id: str) -> None:
        """切换到指定订单并加载详情。"""
        self._order_id = order_id
        self.refresh()

    def refresh(self) -> None:
        """重新读取订单详情并刷新全部区块。"""
        if not self._order_id:
            return
        try:
            self._detail = self._services.order.detail(self._session, self._order_id)
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        self._render()

    def _render(self) -> None:
        """根据 OrderDetail 刷新状态卡、时间线、明细、信息与按钮。"""
        detail = self._detail
        if detail is None:
            return
        order = detail.order
        self._render_status(order)
        self._render_timeline(order)
        self._render_items(order)
        self._render_info(order, detail)
        self._render_actions(order)
        self._scroll.verticalScrollBar().setValue(0)

    def _render_status(self, order: Order) -> None:
        """状态大字、副标题与实付金额。"""
        background, foreground = theme.STATUS_COLORS.get(
            order.status.value, (theme.NEUTRAL_BG, theme.NEUTRAL)
        )
        self._status_label.setText(order.status.value)
        self._status_label.setStyleSheet(
            f"font-size: {theme.FONT_SIZE_XL}px; font-weight: 600; color: {foreground};"
            f" background: {background}; border-radius: {theme.RADIUS_BADGE}px;"
            f" padding: 2px 10px;"
        )
        self._status_hint.setText(STATUS_SUBTITLES.get(order.status, ""))
        self._status_amount.setText(format_money(order.payable_cents))
        self._header.subtitle_label.setText(
            f"{order.order_id} · {order.shop_name_snapshot}"
        )
        self._header.subtitle_label.setVisible(True)

    def _render_timeline(self, order: Order) -> None:
        """六节点时间线：已支付→已接单→制作完成→待配送→已送达→已完成。

        每次渲染都新建一张卡片整体替换旧卡片：行数是固定 6 行，但如果往
        「初始化时创建的空布局」里追加控件，滚动区不会重新计算卡片高度，
        会出现六行文字互相重叠的问题。
        """
        nodes = self._timeline_nodes(order)
        current_index = self._current_node_index(order)
        card = Card(spacing=theme.SPACING_SM)
        title = QLabel("订单进度")
        title.setObjectName(theme.OBJECT_SUBTITLE)
        card.body().addWidget(title)
        layout = QVBoxLayout()
        layout.setSpacing(theme.SPACING_SM)
        card.body().addLayout(layout)
        for index, (node_title, moment) in enumerate(nodes):
            if index < current_index:
                color = theme.PRIMARY
                mark = "●"
            elif index == current_index:
                color = theme.PRIMARY_STRONG
                mark = "●"
            else:
                color = theme.TEXT_DISABLED
                mark = "○"
            row = QWidget()
            row.setFixedHeight(_TIMELINE_ROW_HEIGHT)
            row_layout = QHBoxLayout(row)
            row_layout.setContentsMargins(0, 0, 4, 0)
            row_layout.setSpacing(theme.SPACING_SM)
            dot = QLabel(mark)
            dot.setFixedWidth(14)
            dot.setStyleSheet(f"color: {color}; font-size: 14px;")
            label = QLabel(node_title)
            label.setMinimumHeight(22)
            label.setStyleSheet(
                f"color: {theme.TEXT_PRIMARY if index <= current_index else theme.TEXT_TERTIARY};"
                f" font-weight: {'600' if index == current_index else '400'};"
            )
            when = QLabel(format_time(moment) if moment else "—")
            when.setObjectName(theme.OBJECT_CAPTION)
            when.setFixedWidth(130)
            when.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
            row_layout.addWidget(dot)
            row_layout.addWidget(label, 1)
            row_layout.addWidget(when)
            layout.addWidget(row)
        position = self._content_layout.indexOf(self._timeline_card)
        self._content_layout.removeWidget(self._timeline_card)
        self._timeline_card.deleteLater()
        self._content_layout.insertWidget(max(0, position), card)
        self._timeline_card = card

    @staticmethod
    def _timeline_nodes(order: Order) -> list[tuple[str, object]]:
        """订单时间戳 → 六节点（缺失节点显示 —）。"""
        return [
            ("已支付", order.paid_at),
            ("已接单·制作中", order.accepted_at),
            ("制作完成", order.manufactured_at),
            ("待配送·等待骑手取餐", order.dispatch_ready_at),
            ("已送达", order.delivered_at),
            ("已完成", order.completed_at),
        ]

    @staticmethod
    def _current_node_index(order: Order) -> int:
        """当前进度落在第几个节点（未来节点返回 -1）。"""
        mapping = {
            OrderStatus.PENDING_PAYMENT: -1,
            OrderStatus.PAID_WAITING_ACCEPT: 0,
            OrderStatus.ACCEPTED_COOKING: 1,
            OrderStatus.READY_TO_DISPATCH: 2,
            OrderStatus.DISPATCHING: 3,
            OrderStatus.DELIVERED: 4,
            OrderStatus.COMPLETED: 5,
        }
        return mapping.get(order.status, -1)

    def _render_items(self, order: Order) -> None:
        """商品明细表。"""
        table = self._items_table
        table.setRowCount(0)
        for row, item in enumerate(order.items):
            table.insertRow(row)
            table.setItem(row, 0, make_cell(item.dish_name_snapshot))
            table.setItem(
                row, 1, make_cell(format_money(item.unit_price_cents_snapshot),
                                  align=Qt.AlignRight | Qt.AlignVCenter)
            )
            table.setItem(row, 2, make_cell(str(item.qty)))
            table.setItem(
                row, 3, make_cell(format_money(item.subtotal_cents),
                                  align=Qt.AlignRight | Qt.AlignVCenter)
            )
        set_column_widths(table, [None, 110, 80, 110])
        fit_table_height(table, len(order.items))

    def _render_info(self, order: Order, detail: OrderDetail) -> None:
        """订单号、下单时间、地址、备注与售后/评价说明。"""
        self._clear_info()
        rows = [
            ("订单号", order.order_id),
            ("下单时间", format_time(order.created_at)),
            ("配送地址", order.delivery_address),
            ("支付方式", order.payment_method.value if order.payment_method else "—"),
            ("备注", order.remark or "—"),
        ]
        if detail.refund_note:
            rows.append(("取消/退款原因", detail.refund_note))
        if detail.review_note:
            rows.append(("我的评价", detail.review_note))
        for caption, value in rows:
            self._info_layout.addWidget(self._info_row(caption, value))

    def _render_actions(self, order: Order) -> None:
        """按状态重建操作按钮（每轮先清空）。"""
        while self._actions_layout.count() > 1:
            item = self._actions_layout.takeAt(0)
            widget = item.widget() if item is not None else None
            if widget is not None:
                widget.hide()
                widget.setParent(None)
                widget.deleteLater()
        buttons: list[QWidget] = []
        leading: list[QWidget] = []
        if order.status is OrderStatus.PENDING_PAYMENT:
            pay_button = make_button("立即支付", "primary")
            pay_button.clicked.connect(self._on_pay)
            cancel_button = make_button("取消订单", "outline")
            cancel_button.clicked.connect(self._on_cancel)
            buttons = [pay_button, cancel_button]
        elif order.status is OrderStatus.PAID_WAITING_ACCEPT:
            cancel_button = make_button("取消订单", "outline")
            cancel_button.clicked.connect(self._on_cancel)
            buttons = [cancel_button]
            pending = self._pending_price_change()
            if pending is not None:
                leading.append(self._price_change_banner(pending))
        elif order.status is OrderStatus.DELIVERED:
            confirm_button = make_button("确认收货", "primary")
            confirm_button.clicked.connect(self._on_confirm_receipt)
            buttons = [confirm_button]
        elif order.status is OrderStatus.COMPLETED:
            if not (self._detail and self._detail.review_note):
                review_button = make_button("评价订单", "primary")
                review_button.clicked.connect(
                    lambda: self.review_requested.emit(self._order_id)
                )
                buttons = [review_button]
        if order.can_request_refund():
            refund_button = make_button("申请退款", "outline")
            refund_button.clicked.connect(
                lambda: self.aftersale_requested.emit(self._order_id)
            )
            buttons.append(refund_button)
        if order.status in (OrderStatus.REFUNDING, OrderStatus.REFUNDED):
            progress_button = make_button("查看售后进度", "outline")
            progress_button.clicked.connect(
                lambda: self.aftersale_requested.emit(self._order_id)
            )
            buttons.append(progress_button)
        for index, button in enumerate(buttons):
            self._actions_layout.insertWidget(index, button)
        for widget in reversed(leading):
            self._actions_layout.insertWidget(0, widget)
        self._actions_card.setVisible(bool(buttons or leading))

    # ------------------------------------------------------------------
    # 动作
    # ------------------------------------------------------------------

    def _pending_price_change(self) -> object | None:
        """待顾客确认的改价申请。"""
        try:
            return self._services.order.pending_price_change(self._order_id)
        except WaimaiError:
            return None

    def _price_change_banner(self, request: object) -> QWidget:
        """改价确认条：原价→新价，附接受/拒绝。"""
        banner = Card(spacing=theme.SPACING_XS)
        title = QLabel("商家申请改价")
        title.setObjectName(theme.OBJECT_SUBTITLE)
        old = format_money(request.old_payable_cents)
        new = format_money(request.new_payable_cents)
        hint = QLabel(f"{old} → {new}（{request.note or '无备注'}），确认后生效")
        hint.setObjectName(theme.OBJECT_CAPTION)
        accept_button = make_button("接受改价", "primary", small=True)
        accept_button.clicked.connect(lambda: self._on_price_change(True))
        reject_button = make_button("拒绝（取消订单）", "outline", small=True)
        reject_button.clicked.connect(lambda: self._on_price_change(False))
        row = QHBoxLayout()
        row.addWidget(hint)
        row.addStretch(1)
        row.addWidget(reject_button)
        row.addWidget(accept_button)
        banner.body().addWidget(title)
        banner.body().addLayout(row)
        return banner

    def _on_price_change(self, accept: bool) -> None:
        """接受或拒绝改价。"""
        text = "接受改价后订单将按新金额结算。" if accept else "拒绝改价将取消订单并全额退款。"
        if not confirm(self, "确认改价", text, ok_text="接受" if accept else "拒绝"):
            return
        try:
            self._services.order.respond_price_change(
                self._session, self._order_id, accept
            )
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        toast(self.window(), "已接受改价" if accept else "已拒绝改价", "success")
        self.refresh()

    def _on_pay(self) -> None:
        """模拟支付当前订单。"""
        try:
            self._services.order.pay(
                self._session, self._order_id, PaymentMethod.WECHAT
            )
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        toast(self.window(), "支付成功，等待商家接单", "success")
        self.refresh()

    def _on_cancel(self) -> None:
        """取消订单（二次确认）。"""
        if not confirm(
            self,
            "取消订单",
            "确认取消该订单？已支付金额将原路退回，库存自动回补。",
            ok_text="确认取消",
            danger=True,
        ):
            return
        try:
            self._services.order.cancel(self._session, self._order_id, "顾客主动取消")
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        toast(self.window(), "订单已取消", "success")
        self.refresh()

    def _on_confirm_receipt(self) -> None:
        """确认收货。"""
        if not confirm(self, "确认收货", "确认已收到餐品？确认后订单完成并可评价。"):
            return
        try:
            self._services.order.confirm_receipt(self._session, self._order_id)
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        toast(self.window(), "已确认收货", "success")
        self.refresh()

    # ------------------------------------------------------------------
    # 小工具
    # ------------------------------------------------------------------

    def _clear_info(self) -> None:
        """清空订单信息行。"""
        clear_layout(self._info_layout)

    def _info_row(self, caption: str, value: str) -> QWidget:
        """「字段名 …… 值」一行。"""
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        label = QLabel(caption)
        label.setObjectName(theme.OBJECT_MUTED)
        label.setFixedWidth(96)
        content = QLabel(value or "—")
        content.setWordWrap(True)
        layout.addWidget(label)
        layout.addWidget(content, 1)
        return row


class ReviewDialog(QDialog):
    """评价对话框：1~5 星 + 文字评价，提交后由调用方刷新详情。"""

    def __init__(
        self,
        services: object,
        session: Session,
        order_id: str,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self._services = services
        self._session = session
        self._order_id = order_id
        self.setWindowTitle("评价订单")
        self.setMinimumWidth(440)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(theme.SPACING_MD)

        title = QLabel("本次用餐体验如何？")
        title.setObjectName(theme.OBJECT_SUBTITLE)
        self._level = QComboBox()
        for level in range(5, 0, -1):
            self._level.addItem(f"{level} 星 · {self._level_text(level)}", level)
        self._content = QTextEdit()
        self._content.setPlaceholderText("说说菜品口味与配送体验（选填）")
        self._content.setFixedHeight(96)
        layout.addWidget(title)
        layout.addWidget(self._level)
        layout.addWidget(self._content)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel_button = make_button("取消", "outline")
        cancel_button.clicked.connect(self.reject)
        submit_button = make_button("提交评价", "primary")
        submit_button.clicked.connect(self._on_submit)
        buttons.addWidget(cancel_button)
        buttons.addWidget(submit_button)
        layout.addLayout(buttons)

    @staticmethod
    def _level_text(level: int) -> str:
        """星级文案。"""
        return {
            5: "非常满意",
            4: "满意",
            3: "一般",
            2: "不满意",
            1: "非常不满意",
        }.get(level, "满意")

    def _on_submit(self) -> None:
        """调用 order.review 提交评价。"""
        try:
            self._services.order.review(
                self._session,
                self._order_id,
                int(self._level.currentData()),
                self._content.toPlainText().strip(),
            )
        except WaimaiError as exc:
            toast(self.parentWidget() or self, exc.message, "error")
            return
        toast(self.parentWidget() or self, "评价已提交，感谢反馈", "success")
        self.accept()
