"""顾客点餐页（对应实验二界面 1 左半）：选店 → 分类筛选 → 加购 → 去结算。

页面只负责展示与转发动作：购物车数量、库存、售罄状态全部来自
``services.catalog.shop_menu`` 与 ``services.cart.view``，不自己算价格；
结算由 :class:`~waimai.ui.pages.customer_cart.CustomerCartPage` 完成。
"""

from __future__ import annotations

from PyQt5.QtCore import Qt, pyqtSignal
from PyQt5.QtWidgets import (
    QComboBox,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QScrollArea,
    QVBoxLayout,
    QWidget,
)

from waimai.domain.entities import Dish, Session
from waimai.domain.errors import WaimaiError
from waimai.services.views import CartView, ShopMenu

from .. import theme
from ..widgets import Card, EmptyState, PageHeader, format_money, make_button, money_label, toast

#: 分类侧栏里「全部」这一项的中文文案。
ALL_CATEGORY = "全部"


class _DishCard(Card):
    """单个菜品卡片：名称、描述、价格、月售、库存与加购按钮。"""

    add_requested = pyqtSignal(str)

    def __init__(self, dish: Dish, stock: int, parent: QWidget | None = None) -> None:
        super().__init__(parent, spacing=theme.SPACING_XS)
        self.setMinimumHeight(148)
        main_row = QHBoxLayout()
        main_row.setSpacing(theme.SPACING_MD)

        text_col = QVBoxLayout()
        text_col.setSpacing(theme.SPACING_XS)
        name = QLabel(dish.name)
        name.setObjectName(theme.OBJECT_SUBTITLE)
        desc = QLabel(dish.description or "暂无描述")
        desc.setObjectName(theme.OBJECT_CAPTION)
        desc.setWordWrap(True)
        sales = QLabel(f"月售 {dish.sales_count}")
        sales.setObjectName(theme.OBJECT_CAPTION)
        text_col.addWidget(name)
        text_col.addWidget(desc)
        text_col.addWidget(money_label(format_money(dish.price_cents)))
        text_col.addWidget(sales)
        text_col.addStretch(1)

        action_col = QVBoxLayout()
        action_col.setSpacing(theme.SPACING_XS)
        action_col.setAlignment(Qt.AlignRight | Qt.AlignTop)
        if stock <= 0:
            out_of_stock = QLabel("已售罄")
            out_of_stock.setFixedHeight(theme.BADGE_HEIGHT)
            out_of_stock.setAlignment(Qt.AlignCenter)
            out_of_stock.setStyleSheet(
                f"background-color: {theme.NEUTRAL_BG}; color: {theme.NEUTRAL};"
                f" border-radius: {theme.RADIUS_BADGE}px; padding: 0 8px; font-size: 12px;"
            )
            stock_label = QLabel("库存 0 份")
            stock_label.setStyleSheet(f"color: {theme.DANGER}; font-size: 12px;")
            button = make_button("已售罄", "outline", small=True)
            button.setEnabled(False)
            action_col.addWidget(out_of_stock, 0, Qt.AlignRight)
            action_col.addWidget(stock_label, 0, Qt.AlignRight)
            action_col.addWidget(button, 0, Qt.AlignRight)
        else:
            stock_label = QLabel(f"库存 {stock} 份")
            stock_label.setObjectName(theme.OBJECT_CAPTION)
            button = make_button("加入购物车", "primary", small=True)
            button.clicked.connect(
                lambda _checked=False, dish_id=dish.dish_id: self.add_requested.emit(dish_id)
            )
            action_col.addWidget(stock_label, 0, Qt.AlignRight)
            action_col.addWidget(button, 0, Qt.AlignRight)
        main_row.addLayout(text_col, 1)
        main_row.addLayout(action_col)
        self.body().addLayout(main_row)


class CustomerHomePage(QWidget):
    """顾客点餐主页面。"""

    checkout_requested = pyqtSignal()

    def __init__(self, services: object, session: Session) -> None:
        super().__init__()
        self._services = services
        self._session = session
        self._menu: ShopMenu | None = None
        self._cart_view: CartView | None = None
        self._category = ALL_CATEGORY
        self._build_ui()
        self.refresh()

    # ------------------------------------------------------------------
    # 布局
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        """搭建「标题 + 店铺信息 + 分类/菜品 + 底部购物车条」四段式布局。"""
        layout = QVBoxLayout(self)
        layout.setContentsMargins(
            theme.PAGE_MARGIN, theme.PAGE_MARGIN, theme.PAGE_MARGIN, theme.PAGE_MARGIN
        )
        layout.setSpacing(theme.SPACING_LG)
        self.setObjectName(theme.OBJECT_PAGE)

        header = PageHeader("点餐", "选好菜品加入购物车，去结算下单")
        shop_caption = QLabel("店铺")
        shop_caption.setObjectName(theme.OBJECT_CAPTION)
        self._shop_combo = QComboBox()
        self._shop_combo.setMinimumWidth(240)
        self._shop_combo.currentIndexChanged.connect(self._on_shop_changed)
        refresh_button = make_button("刷新", "outline", small=True)
        refresh_button.clicked.connect(self.refresh)
        header.add_action(shop_caption)
        header.add_action(self._shop_combo)
        header.add_action(refresh_button)
        layout.addWidget(header)

        shop_card = Card(spacing=theme.SPACING_XS)
        shop_row = QHBoxLayout()
        shop_row.setSpacing(theme.SPACING_SM)
        self._shop_title = QLabel("—")
        self._shop_title.setObjectName(theme.OBJECT_SUBTITLE)
        self._shop_state = QLabel("")
        self._shop_state.setFixedHeight(theme.BADGE_HEIGHT)
        self._shop_state.setAlignment(Qt.AlignCenter)
        self._shop_rating = QLabel("")
        self._shop_rating.setObjectName(theme.OBJECT_CAPTION)
        shop_row.addWidget(self._shop_title)
        shop_row.addWidget(self._shop_state)
        shop_row.addStretch(1)
        shop_row.addWidget(self._shop_rating)
        self._shop_meta = QLabel("")
        self._shop_meta.setObjectName(theme.OBJECT_CAPTION)
        shop_card.body().addLayout(shop_row)
        shop_card.body().addWidget(self._shop_meta)
        layout.addWidget(shop_card)

        body = QHBoxLayout()
        body.setSpacing(theme.SPACING_MD)
        category_card = Card(padding=theme.SPACING_SM, spacing=theme.SPACING_XS)
        category_card.setFixedWidth(148)
        self._category_list = QListWidget()
        self._category_list.setStyleSheet(
            "QListWidget { border: none; background: transparent; outline: 0; }"
            "QListWidget::item { height: 40px; padding-left: 12px; border-radius: 8px; }"
            "QListWidget::item:selected { background: #FFF1EC; color: #E8590C; }"
        )
        self._category_list.currentItemChanged.connect(self._on_category_changed)
        category_card.body().addWidget(self._category_list)
        body.addWidget(category_card)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setFrameShape(QScrollArea.NoFrame)
        inner = QWidget()
        self._grid = QGridLayout(inner)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setHorizontalSpacing(theme.CARD_GAP)
        self._grid.setVerticalSpacing(theme.CARD_GAP)
        self._grid.setAlignment(Qt.AlignTop)
        self._grid.setColumnStretch(0, 1)
        self._grid.setColumnStretch(1, 1)
        self._scroll.setWidget(inner)
        body.addWidget(self._scroll, 1)
        layout.addLayout(body, 1)

        cart_bar = Card(padding=theme.SPACING_MD, spacing=theme.SPACING_MD, shadow=True)
        cart_row = QHBoxLayout()
        cart_row.setSpacing(theme.SPACING_MD)
        self._cart_count = QLabel("购物车 0 件")
        self._cart_count.setObjectName(theme.OBJECT_MUTED)
        self._cart_total = money_label("￥0.00")
        self._checkout_button = make_button("去结算", "primary")
        self._checkout_button.setMinimumWidth(132)
        self._checkout_button.clicked.connect(self._on_checkout)
        cart_row.addWidget(self._cart_count)
        cart_row.addWidget(self._cart_total)
        cart_row.addStretch(1)
        cart_row.addWidget(self._checkout_button)
        cart_bar.body().addLayout(cart_row)
        layout.addWidget(cart_bar)

    # ------------------------------------------------------------------
    # 数据刷新
    # ------------------------------------------------------------------

    def refresh(self) -> None:
        """重新加载店铺列表与当前店铺菜单（切换页签、下单后调用）。"""
        try:
            shops = self._services.catalog.list_shops()
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        current_shop = self._shop_combo.currentData()
        self._shop_combo.blockSignals(True)
        self._shop_combo.clear()
        for shop in shops:
            self._shop_combo.addItem(shop.name, shop.shop_id)
        self._shop_combo.blockSignals(False)
        if not shops:
            self._show_no_shop()
            return
        index = self._shop_combo.findData(current_shop) if current_shop else 0
        self._shop_combo.setCurrentIndex(max(index, 0))
        self._load_menu(self._shop_combo.currentData())

    def _load_menu(self, shop_id: str | None) -> None:
        """加载某店铺的点餐数据，并刷新店铺信息、分类与菜品卡片。"""
        if not shop_id:
            self._show_no_shop()
            return
        try:
            menu = self._services.catalog.shop_menu(shop_id)
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        self._menu = menu
        self._render_shop(menu)
        self._render_categories(menu.categories)
        self._render_dishes()
        self._refresh_cart_bar()

    def _render_shop(self, menu: ShopMenu) -> None:
        """刷新店铺卡：名称、营业状态、配送信息与平均评分。"""
        shop = menu.shop
        self._shop_title.setText(shop.name)
        is_open = shop.is_open
        if is_open:
            self._shop_state.setText("营业中")
            self._shop_state.setStyleSheet(
                f"background-color: {theme.SUCCESS_BG}; color: {theme.SUCCESS};"
                f" border-radius: {theme.RADIUS_BADGE}px; padding: 0 8px; font-size: 12px;"
            )
        else:
            self._shop_state.setText("休息中")
            self._shop_state.setStyleSheet(
                f"background-color: {theme.NEUTRAL_BG}; color: {theme.NEUTRAL};"
                f" border-radius: {theme.RADIUS_BADGE}px; padding: 0 8px; font-size: 12px;"
            )
        self._shop_meta.setText(
            f"配送 30 分钟  |  起送 {format_money(shop.min_order_cents)}"
            f"  |  配送费 {format_money(shop.delivery_fee_cents)}"
            f"  |  打包费 {format_money(shop.packing_fee_cents)}"
        )
        rating = f"评分 {menu.average_rating:.1f}" if menu.average_rating else "暂无评分"
        self._shop_rating.setText(rating)

    def _render_categories(self, categories: list[str]) -> None:
        """刷新左侧分类栏，尽量保留用户当前选中的分类。"""
        names = [ALL_CATEGORY, *categories]
        wanted = self._category if self._category in names else ALL_CATEGORY
        self._category_list.blockSignals(True)
        self._category_list.clear()
        for name in names:
            self._category_list.addItem(QListWidgetItem(name))
        index = names.index(wanted)
        self._category_list.setCurrentRow(index)
        self._category_list.blockSignals(False)
        self._category = wanted

    def _render_dishes(self) -> None:
        """按当前分类重建菜品卡片网格；空分类显示空态。"""
        while self._grid.count():
            item = self._grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        menu = self._menu
        if menu is None:
            return
        dishes = [
            dish
            for dish in menu.dishes
            if self._category in (ALL_CATEGORY, dish.category)
        ]
        if not dishes:
            empty = EmptyState("该分类暂无在售菜品", "换一个分类看看，或稍后再来")
            self._grid.addWidget(empty, 0, 0, 1, 2)
            return
        for index, dish in enumerate(dishes):
            card = _DishCard(dish, menu.stock_of(dish.dish_id))
            card.add_requested.connect(self._add_to_cart)
            self._grid.addWidget(card, index // 2, index % 2)

    def _show_no_shop(self) -> None:
        """没有任何可点店铺时的空态。"""
        self._menu = None
        self._shop_title.setText("暂无营业店铺")
        self._shop_state.setText("休息中")
        self._shop_meta.setText("平台还没有可点单的店铺，请稍后再试")
        self._category_list.clear()
        while self._grid.count():
            item = self._grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.setParent(None)
                widget.deleteLater()
        self._grid.addWidget(
            EmptyState("暂无可点店铺", "平台还没有可点单的店铺，请联系管理员"), 0, 0, 1, 2
        )

    def _refresh_cart_bar(self) -> None:
        """从购物车服务读取件数与合计金额，更新底部购物车条。"""
        try:
            view = self._services.cart.view(self._session.user_id)
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        self._update_cart_bar(view)

    def _update_cart_bar(self, view: CartView) -> None:
        """按购物车视图刷新件数、合计与按钮可用态。"""
        self._cart_view = view
        quantity = view.cart.total_qty() if view.cart is not None else 0
        self._cart_count.setText(f"购物车 {quantity} 件")
        self._cart_total.setText(format_money(view.payable_cents))
        self._checkout_button.setEnabled(not view.is_empty)

    # ------------------------------------------------------------------
    # 事件
    # ------------------------------------------------------------------

    def _on_shop_changed(self, _index: int) -> None:
        """切换店铺：重新加载菜单（购物车跨店限制由 CartService 负责）。"""
        self._load_menu(self._shop_combo.currentData())

    def _on_category_changed(self, current: QListWidgetItem | None, _previous: object) -> None:
        """切换分类：按新分类重建菜品网格。"""
        if current is None:
            return
        self._category = current.text()
        self._render_dishes()

    def _add_to_cart(self, dish_id: str) -> None:
        """加购：库存、上架、跨店、单品上限的校验全部交给 CartService。"""
        try:
            view = self._services.cart.add(self._session.user_id, dish_id)
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        self._update_cart_bar(view)
        toast(self.window(), "已加入购物车", "success")

    def _on_checkout(self) -> None:
        """去结算：有阻断提示（休息中 / 未达起送价 / 库存变化）时先提示。"""
        view = self._cart_view
        if view is None or view.is_empty:
            toast(self.window(), "购物车还是空的，先选几道菜吧", "info")
            return
        if view.warnings:
            toast(self.window(), "；".join(view.warnings), "error")
            return
        self.checkout_requested.emit()
