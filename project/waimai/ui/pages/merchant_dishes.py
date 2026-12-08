"""商家菜品与库存（对应实验二界面 4）：在上架/下架、改价与补货。

库存作用域是「店铺 + 菜品 + 当日」，补货走 ``top_up_stock`` 累加当日库存，
改价只影响新订单（订单明细保存价格快照），这两条在页面上都有文字提示。
"""

from __future__ import annotations

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QBrush, QColor
from PyQt5.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QSpinBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from waimai.domain.entities import Shop, Session
from waimai.domain.errors import WaimaiError
from waimai.services.views import StockLine

from .. import theme
from ..widgets import (
    Card,
    PageHeader,
    StatusBadge,
    clear_table,
    confirm,
    format_money,
    make_button,
    make_cell,
    make_table,
    set_column_widths,
    toast,
)

#: 库存低于该值时标红提示补货。
LOW_STOCK = 5

#: 常用分类（新增菜品下拉可编辑）。
CATEGORIES = ["招牌", "热销", "主食", "素菜", "小吃", "饮品", "凉菜"]


class DishDialog(QDialog):
    """新增/编辑菜品的对话框（名称、分类、价格、描述）。"""

    def __init__(
        self,
        title: str,
        parent: QWidget | None = None,
        *,
        name: str = "",
        price_cents: int = 0,
        category: str = "主食",
        description: str = "",
    ) -> None:
        """按初始值构建表单。"""
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setMinimumWidth(420)
        layout = QVBoxLayout(self)
        margins = (theme.SPACING_XL,) * 4
        layout.setContentsMargins(*margins)
        layout.setSpacing(theme.SPACING_MD)

        self._name = QLineEdit(name)
        self._category = QComboBox()
        self._category.setEditable(True)
        self._category.addItems(CATEGORIES)
        self._category.setCurrentText(category)
        self._price = QDoubleSpinBox()
        self._price.setRange(0.01, 9999.0)
        self._price.setDecimals(2)
        self._price.setValue(price_cents / 100)
        self._price.setSuffix(" 元")
        self._description = QLineEdit(description)
        self._description.setPlaceholderText("口味、配料等简要说明")

        layout.addWidget(QLabel("菜品信息"))
        layout.addWidget(self._name)
        layout.addWidget(self._category)
        layout.addWidget(self._price)
        layout.addWidget(self._description)
        hint = QLabel("改价仅影响新订单；已下单订单按下单时价格结算。")
        hint.setObjectName(theme.OBJECT_CAPTION)
        hint.setWordWrap(True)
        layout.addWidget(hint)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = make_button("取消", "outline", small=True)
        cancel.clicked.connect(self.reject)
        submit = make_button("保存", "primary", small=True)
        submit.clicked.connect(self._on_submit)
        buttons.addWidget(cancel)
        buttons.addWidget(submit)
        layout.addLayout(buttons)

    def _on_submit(self) -> None:
        """校验后接受。"""
        if not self._name.text().strip():
            toast(self, "请填写菜品名称", "error")
            return
        self.accept()

    def values(self) -> tuple[str, int, str, str]:
        """返回（名称，价格分，分类，描述）。"""
        return (
            self._name.text().strip(),
            int(round(self._price.value() * 100)),
            self._category.currentText().strip() or "主食",
            self._description.text().strip(),
        )


class MerchantDishesPage(QWidget):
    """菜品与库存：营业开关、菜品表格与行内操作。"""

    def __init__(self, services: object, session: Session) -> None:
        super().__init__()
        self._services = services
        self._session = session
        self._shop: Shop | None = None
        self._lines: list[StockLine] = []
        self._table: QTableWidget
        self._open_box: QCheckBox
        self._summary: QLabel
        self._build_ui()
        self.refresh()

    # ------------------------------------------------------------------
    # 布局
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        """标题 + 营业状态 + 提示条 + 表格。"""
        self.setObjectName(theme.OBJECT_PAGE)
        layout = QVBoxLayout(self)
        margin = theme.PAGE_MARGIN
        layout.setContentsMargins(margin, margin, margin, margin)
        layout.setSpacing(theme.SPACING_LG)

        header = PageHeader("菜品与库存", "改价仅影响新订单，历史订单按下单时价格结算")
        add_button = make_button("+ 新增菜品", "primary", small=True)
        add_button.clicked.connect(self._on_create_dish)
        refresh = make_button("刷新", "outline", small=True)
        refresh.clicked.connect(self.refresh)
        header.add_action(add_button)
        header.add_action(refresh)
        layout.addWidget(header)

        status_card = Card()
        status_row = QHBoxLayout()
        self._open_box = QCheckBox("营业中（停止营业后不接新订单）")
        self._open_box.toggled.connect(self._on_toggle_open)
        status_row.addWidget(self._open_box)
        status_row.addStretch(1)
        self._summary = QLabel("")
        self._summary.setObjectName(theme.OBJECT_CAPTION)
        status_row.addWidget(self._summary)
        status_card.body().addLayout(status_row)
        status_card.body().addWidget(
            self._caption("库存按「店铺 + 菜品 + 当日」维护，补货会累加当日库存；售罄菜品顾客端自动置灰。")
        )
        layout.addWidget(status_card)

        self._table = make_table(["菜品", "分类", "单价", "今日库存", "售卖状态", "操作"])
        set_column_widths(self._table, [None, 90, 90, 100, 110, 150])
        layout.addWidget(self._table, 1)

    @staticmethod
    def _caption(text: str) -> QLabel:
        """说明文字标签。"""
        label = QLabel(text)
        label.setObjectName(theme.OBJECT_CAPTION)
        label.setWordWrap(True)
        return label

    # ------------------------------------------------------------------
    # 数据
    # ------------------------------------------------------------------

    def refresh(self) -> None:
        """加载店铺与菜品库存。"""
        try:
            self._shop = self._services.catalog.my_shop(self._session)
            self._lines = self._services.catalog.stock_lines(self._session)
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        self._open_box.blockSignals(True)
        self._open_box.setChecked(self._shop.is_open)
        self._open_box.blockSignals(False)
        self._fill_table()

    def _fill_table(self) -> None:
        """渲染菜品表格。"""
        table = self._table
        clear_table(table)
        on_sale_count = 0
        for row, line in enumerate(self._lines):
            table.insertRow(row)
            if line.on_sale:
                on_sale_count += 1
            table.setItem(row, 0, make_cell(line.dish.name))
            table.setItem(row, 1, make_cell(line.dish.category))
            table.setItem(row, 2, make_cell(format_money(line.dish.price_cents)))
            table.setItem(row, 3, self._stock_cell(line))
            table.setCellWidget(row, 4, self._sale_cell(line))
            table.setCellWidget(row, 5, self._actions_cell(line))
        total = len(self._lines)
        self._summary.setText(f"共 {total} 道菜 · {on_sale_count} 道在售")

    @staticmethod
    def _stock_cell(line: StockLine) -> QTableWidgetItem:
        """库存单元格：售罄/偏低时标红。"""
        text = "已售罄" if line.quantity <= 0 else f"{line.quantity} 份"
        item = QTableWidgetItem(text)
        item.setTextAlignment(Qt.AlignLeft | Qt.AlignVCenter)
        if line.quantity <= LOW_STOCK:
            item.setForeground(QBrush(QColor(theme.DANGER)))
        return item

    @staticmethod
    def _sale_cell(line: StockLine) -> QWidget:
        """售卖状态徽标。"""
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(4, 0, 4, 0)
        row.addWidget(StatusBadge("在售" if line.on_sale else "已下架"))
        row.addStretch(1)
        return holder

    def _actions_cell(self, line: StockLine) -> QWidget:
        """行内操作：上下架、改价、补货。"""
        holder = QWidget()
        row = QHBoxLayout(holder)
        row.setContentsMargins(4, 0, 4, 0)
        row.setSpacing(theme.SPACING_SM)
        toggle_text = "下架" if line.on_sale else "上架"
        toggle = make_button(toggle_text, "link", small=True)
        toggle.clicked.connect(lambda _checked=False, l=line: self._on_toggle_sale(l))
        edit = make_button("改价", "link", small=True)
        edit.clicked.connect(lambda _checked=False, l=line: self._on_edit_price(l))
        top_up = make_button("补货", "link", small=True)
        top_up.clicked.connect(lambda _checked=False, l=line: self._on_top_up(l))
        row.addWidget(toggle)
        row.addWidget(edit)
        row.addWidget(top_up)
        row.addStretch(1)
        return holder

    # ------------------------------------------------------------------
    # 动作
    # ------------------------------------------------------------------

    def _on_toggle_open(self, checked: bool) -> None:
        """切换店铺营业状态。"""
        try:
            self._services.catalog.set_shop_open(self._session, checked)
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            self._open_box.blockSignals(True)
            self._open_box.setChecked(not checked)
            self._open_box.blockSignals(False)
            return
        toast(self.window(), "已开始营业" if checked else "已暂停接单", "success")

    def _on_toggle_sale(self, line: StockLine) -> None:
        """上架/下架菜品。"""
        try:
            self._services.catalog.set_on_sale(
                self._session, line.dish.dish_id, not line.on_sale
            )
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        toast(self.window(), "已上架" if not line.on_sale else "已下架", "success")
        self.refresh()

    def _on_create_dish(self) -> None:
        """新增菜品。"""
        dialog = DishDialog("新增菜品", self)
        if dialog.exec_() != QDialog.Accepted:
            return
        name, price_cents, category, description = dialog.values()
        try:
            self._services.catalog.create_dish(
                self._session, name, price_cents, category, description
            )
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        toast(self.window(), "菜品已创建，请补货后开售", "success")
        self.refresh()

    def _on_edit_price(self, line: StockLine) -> None:
        """改价（二次确认，提示不影响历史订单）。"""
        dialog = DishDialog(
            "修改菜品",
            self,
            name=line.dish.name,
            price_cents=line.dish.price_cents,
            category=line.dish.category,
            description=line.dish.description,
        )
        if dialog.exec_() != QDialog.Accepted:
            return
        name, price_cents, category, description = dialog.values()
        if price_cents != line.dish.price_cents and not confirm(
            self,
            "确认改价",
            f"将「{name}」价格改为 {format_money(price_cents)}？"
            "改价只影响新订单，已下单订单按下单时价格结算。",
            ok_text="确认改价",
        ):
            return
        try:
            self._services.catalog.update_dish(
                self._session,
                line.dish.dish_id,
                name,
                price_cents,
                category,
                description,
            )
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        toast(self.window(), "菜品已更新", "success")
        self.refresh()

    def _on_top_up(self, line: StockLine) -> None:
        """补货：累加当日库存。"""
        spin = QSpinBox()
        spin.setRange(1, 999)
        spin.setValue(10)
        spin.setSuffix(" 份")
        dialog = QDialog(self)
        dialog.setWindowTitle("补货")
        layout = QVBoxLayout(dialog)
        margins = (theme.SPACING_XL,) * 4
        layout.setContentsMargins(*margins)
        layout.setSpacing(theme.SPACING_MD)
        layout.addWidget(QLabel(f"{line.dish.name}（今日剩余 {line.quantity} 份）"))
        layout.addWidget(spin)
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        cancel = make_button("取消", "outline", small=True)
        cancel.clicked.connect(dialog.reject)
        submit = make_button("确认补货", "primary", small=True)
        submit.clicked.connect(dialog.accept)
        buttons.addWidget(cancel)
        buttons.addWidget(submit)
        layout.addLayout(buttons)
        if dialog.exec_() != QDialog.Accepted:
            return
        try:
            new_qty = self._services.catalog.top_up_stock(
                self._session, line.dish.dish_id, spin.value()
            )
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        toast(self.window(), f"补货成功，今日库存 {new_qty} 份", "success")
        self.refresh()
