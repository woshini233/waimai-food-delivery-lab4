"""顾客确认订单页（对应实验二界面 1 右半）：明细、费用、地址、备注与提交。

下单动作分两步：``order.place_order`` 生成「待支付」订单（事务内扣库存），
``order.pay`` 调模拟支付网关把订单推进到「已支付待接单」。支付失败时订单
仍然保留在「我的订单」里，用户可稍后重新支付，不会丢单。
"""

from __future__ import annotations

from uuid import uuid4

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSpinBox,
    QTableWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from waimai.domain.entities import Order, Session
from waimai.domain.enums import PaymentMethod
from waimai.domain.errors import PaymentError, WaimaiError
from waimai.services.views import CartView

from .. import theme
from ..widgets import (
    Card,
    PageHeader,
    confirm,
    format_money,
    make_button,
    make_cell,
    make_table,
    money_label,
    set_column_widths,
    toast,
)

#: 支付方式下拉框的选项与枚举值（顺序与实验二原型一致）。
PAYMENT_OPTIONS = [
    ("微信支付", PaymentMethod.WECHAT),
    ("支付宝", PaymentMethod.ALIPAY),
    ("余额支付", PaymentMethod.BALANCE),
]


class CustomerCartPage(QWidget):
    """确认订单页：顾客核对并提交购物车。"""

    back_requested = pyqtSignal()
    order_placed = pyqtSignal(object)

    def __init__(self, services: object, session: Session) -> None:
        super().__init__()
        self._services = services
        self._session = session
        self._view: CartView | None = None
        self._updating = False
        self._address: QLineEdit
        self._items_table: QTableWidget
        self._remark: QTextEdit
        self._fee_card: Card
        self._fee_amounts: dict[str, QLabel]
        self._payable: QLabel
        self._warnings: QLabel
        self._method_combo: QComboBox
        self._submit_button: QPushButton
        self._build_ui()
        self.refresh()

    # ------------------------------------------------------------------
    # 布局
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        """页面外壳：标题 + 左右两栏。"""
        self.setObjectName(theme.OBJECT_PAGE)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(
            theme.PAGE_MARGIN, theme.PAGE_MARGIN, theme.PAGE_MARGIN, theme.PAGE_MARGIN
        )
        layout.setSpacing(theme.SPACING_LG)
        layout.addWidget(self._build_header())
        body = QHBoxLayout()
        body.setSpacing(theme.SPACING_LG)
        body.addLayout(self._build_left_column(), 2)
        body.addLayout(self._build_right_column(), 1)
        layout.addLayout(body, 1)

    def _build_header(self) -> PageHeader:
        """标题 + 返回点餐按钮。"""
        header = PageHeader("确认订单", "核对配送信息与费用后提交，提交后商家 15 分钟内接单")
        back_button = make_button("返回点餐", "outline", small=True)
        back_button.clicked.connect(self.back_requested.emit)
        header.add_action(back_button)
        return header

    def _build_left_column(self) -> QVBoxLayout:
        """左栏：配送地址、商品明细、订单备注。"""
        left = QVBoxLayout()
        left.setSpacing(theme.SPACING_LG)
        address_card = Card(spacing=theme.SPACING_SM)
        address_title = QLabel("配送地址")
        address_title.setObjectName(theme.OBJECT_SUBTITLE)
        self._address = QLineEdit()
        self._address.setPlaceholderText("例如：南京大学仙林校区 3 栋 512 室")
        address_hint = QLabel("请填写楼栋与房间号，配送员会按此地址送达")
        address_hint.setObjectName(theme.OBJECT_CAPTION)
        address_card.body().addWidget(address_title)
        address_card.body().addWidget(self._address)
        address_card.body().addWidget(address_hint)
        left.addWidget(address_card)

        items_card = Card(spacing=theme.SPACING_SM)
        items_title = QLabel("商品明细")
        items_title.setObjectName(theme.OBJECT_SUBTITLE)
        self._items_table = make_table(["菜品", "单价", "数量", "小计", "操作"])
        self._items_table.setMinimumHeight(220)
        set_column_widths(self._items_table, [None, 90, 90, 90, 80])
        items_card.body().addWidget(items_title)
        items_card.body().addWidget(self._items_table)
        left.addWidget(items_card, 1)

        remark_card = Card(spacing=theme.SPACING_SM)
        remark_title = QLabel("订单备注")
        remark_title.setObjectName(theme.OBJECT_SUBTITLE)
        self._remark = QTextEdit()
        self._remark.setPlaceholderText("口味、餐具等要求，例如：不要香菜，微辣，餐具 2 份")
        self._remark.setFixedHeight(84)
        remark_card.body().addWidget(remark_title)
        remark_card.body().addWidget(self._remark)
        left.addWidget(remark_card)
        return left

    def _build_right_column(self) -> QVBoxLayout:
        """右栏：费用明细、支付方式与提交按钮。"""
        right = QVBoxLayout()
        right.setSpacing(theme.SPACING_LG)
        self._fee_card = Card(spacing=theme.SPACING_SM)
        fee_title = QLabel("费用明细")
        fee_title.setObjectName(theme.OBJECT_SUBTITLE)
        self._fee_amounts: dict[str, QLabel] = {}
        self._fee_card.body().addWidget(fee_title)
        for caption in ("商品小计", "配送费", "打包费"):
            row, amount = self._fee_line(caption)
            self._fee_card.body().addLayout(row)
            self._fee_amounts[caption] = amount
        payable_row = QHBoxLayout()
        payable_caption = QLabel("实付金额")
        payable_caption.setObjectName(theme.OBJECT_SUBTITLE)
        self._payable = money_label("￥0.00")
        payable_row.addWidget(payable_caption)
        payable_row.addStretch(1)
        payable_row.addWidget(self._payable)
        self._warnings = QLabel("")
        self._warnings.setWordWrap(True)
        self._warnings.setStyleSheet(f"color: {theme.WARN}; font-size: 12px;")
        self._warnings.setVisible(False)
        self._fee_card.body().addLayout(payable_row)
        self._fee_card.body().addWidget(self._warnings)
        right.addWidget(self._fee_card)

        pay_card = Card(spacing=theme.SPACING_SM)
        pay_title = QLabel("支付方式")
        pay_title.setObjectName(theme.OBJECT_SUBTITLE)
        self._method_combo = QComboBox()
        for label, method in PAYMENT_OPTIONS:
            self._method_combo.addItem(label, method)
        pay_hint = QLabel("模拟支付网关，不产生真实扣款")
        pay_hint.setObjectName(theme.OBJECT_CAPTION)
        pay_card.body().addWidget(pay_title)
        pay_card.body().addWidget(self._method_combo)
        pay_card.body().addWidget(pay_hint)
        self._submit_button = make_button("提交订单", "primary")
        self._submit_button.clicked.connect(self._on_submit)
        pay_card.body().addWidget(self._submit_button)
        policy = QLabel("※ 下单后商家 15 分钟内未接单将自动退款，菜品价格以下单时为准。")
        policy.setObjectName(theme.OBJECT_CAPTION)
        policy.setWordWrap(True)
        pay_card.body().addWidget(policy)
        right.addWidget(pay_card)
        right.addStretch(1)
        return right

    @staticmethod
    def _fee_line(caption: str) -> tuple[QHBoxLayout, QLabel]:
        """构造「费用名 …… 金额」一行，返回行与金额标签。"""
        row = QHBoxLayout()
        label = QLabel(caption)
        label.setObjectName(theme.OBJECT_MUTED)
        amount = QLabel("￥0.00")
        amount.setObjectName(theme.OBJECT_MUTED)
        amount.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        row.addWidget(label)
        row.addStretch(1)
        row.addWidget(amount)
        return row, amount

    # ------------------------------------------------------------------
    # 数据刷新
    # ------------------------------------------------------------------

    def refresh(self) -> None:
        """重新读取购物车视图并刷新明细与费用。"""
        try:
            view = self._services.cart.view(self._session.user_id)
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        self._view = view
        if view.is_empty:
            self._render_empty()
            return
        self._render_items(view)
        self._render_fees(view)

    def _render_empty(self) -> None:
        """购物车为空：清空表格并提示去点餐。"""
        self._items_table.setRowCount(0)
        self._payable.setText("￥0.00")
        self._submit_button.setEnabled(False)
        self._warnings.setVisible(False)

    def _render_items(self, view: CartView) -> None:
        """重建明细表：菜品 / 单价 / 数量步进器 / 小计 / 删除。"""
        self._updating = True
        table = self._items_table
        table.setRowCount(0)
        for row, item in enumerate(view.cart.items):
            table.insertRow(row)
            spin = QSpinBox()
            spin.setRange(1, 99)
            spin.setValue(item.qty)
            spin.setFixedWidth(84)
            spin.setButtonSymbols(QSpinBox.NoButtons)
            spin.setAlignment(Qt.AlignCenter)
            spin.valueChanged.connect(
                lambda value, dish_id=item.dish_id: self._on_quantity_changed(dish_id, value)
            )
            remove_button = make_button("删除", "linkDanger", small=True)
            remove_button.clicked.connect(
                lambda _checked=False, dish_id=item.dish_id: self._on_remove(dish_id)
            )
            table.setCellWidget(row, 2, spin)
            table.setCellWidget(row, 4, remove_button)
            table.setItem(row, 0, make_cell(item.dish_name))
            table.setItem(row, 1, make_cell(format_money(item.unit_price_cents)))
            table.setItem(row, 3, make_cell(format_money(item.subtotal_cents())))
        self._updating = False

    def _render_fees(self, view: CartView) -> None:
        """刷新费用明细、实付金额、阻断提示与提交按钮。"""
        self._fee_amounts["商品小计"].setText(format_money(view.goods_total_cents))
        self._fee_amounts["配送费"].setText(format_money(view.delivery_fee_cents))
        self._fee_amounts["打包费"].setText(format_money(view.packing_fee_cents))
        self._payable.setText(format_money(view.payable_cents))
        self._submit_button.setText(f"提交订单 · {format_money(view.payable_cents)}")
        self._submit_button.setEnabled(view.can_checkout)
        self._warnings.setText("；".join(view.warnings))
        self._warnings.setVisible(bool(view.warnings))

    # ------------------------------------------------------------------
    # 事件
    # ------------------------------------------------------------------

    def _on_quantity_changed(self, dish_id: str, quantity: int) -> None:
        """调整数量：调用 set_quantity 后只更新费用，不重建表格（避免信号递归）。"""
        if self._updating:
            return
        try:
            view = self._services.cart.set_quantity(
                self._session.user_id, dish_id, quantity
            )
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            self.refresh()
            return
        self._view = view
        self._render_fees(view)

    def _on_remove(self, dish_id: str) -> None:
        """删除某菜品并重建明细表。"""
        try:
            view = self._services.cart.remove(self._session.user_id, dish_id)
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        self._view = view
        if view.is_empty:
            self._render_empty()
            return
        self._render_items(view)
        self._render_fees(view)

    def _on_submit(self) -> None:
        """提交订单：校验 → 二次确认 → 创建订单 → 支付 → 通知外层。"""
        view = self._view
        if view is None or view.is_empty:
            toast(self.window(), "购物车是空的，先回点餐页选菜", "info")
            return
        address = self._address.text().strip()
        if not address:
            toast(self.window(), "请填写配送地址", "error")
            self._address.setFocus()
            return
        if not view.can_checkout:
            toast(self.window(), "；".join(view.warnings) or "当前购物车不能下单", "error")
            return
        payable = format_money(view.payable_cents)
        if not confirm(
            self,
            "提交订单",
            f"确认提交订单？实付金额 {payable}。\n提交后商家需在 15 分钟内接单。",
            ok_text="确认提交",
        ):
            return
        order = self._place_order(address)
        if order is None:
            return
        self._charge(order)

    def _place_order(self, address: str) -> Order | None:
        """调用 place_order 创建待支付订单；失败提示并返回 None。"""
        try:
            return self._services.order.place_order(
                self._session,
                uuid4().hex,
                address,
                self._remark.toPlainText().strip(),
            )
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return None

    def _charge(self, order: Order) -> None:
        """调用 pay 完成模拟支付；失败也把订单交给外层，允许稍后重新支付。"""
        method = self._method_combo.currentData()
        try:
            paid = self._services.order.pay(self._session, order.order_id, method)
        except PaymentError as exc:
            toast(
                self.window(),
                f"订单已创建（{order.order_id}），但支付失败：{exc.message}",
                "error",
            )
            self.order_placed.emit(order)
            return
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        toast(self.window(), f"下单成功，订单号 {paid.order_id}", "success")
        self.order_placed.emit(paid)
