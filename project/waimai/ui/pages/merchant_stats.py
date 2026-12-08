"""商家营业统计：今日指标、订单状态分布、近 7 日趋势与热销 Top5。

趋势图用 ``QPainter`` 手绘柱状条（不引入图表库），数据来自
``report.shop_dashboard`` 的 ``trend`` 列表；空数据时显示 0 而不是留白。
"""

from __future__ import annotations

from PyQt5.QtCore import Qt
from PyQt5.QtGui import QColor, QPainter, QPen
from PyQt5.QtWidgets import (
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from waimai.domain.entities import Session
from waimai.domain.errors import WaimaiError

from .. import theme
from ..widgets import (
    Card,
    EmptyState,
    PageHeader,
    StatusBadge,
    format_money,
    make_button,
    make_cell,
    make_table,
    money_label,
    set_column_widths,
    toast,
)


class TrendChart(QWidget):
    """近 7 日订单量柱状图（纯 QPainter 绘制）。"""

    def __init__(self, parent: QWidget | None = None) -> None:
        """初始化空白图表。"""
        super().__init__(parent)
        self._points: list[dict[str, object]] = []
        self.setMinimumHeight(180)

    def set_points(self, points: list[dict[str, object]]) -> None:
        """更新数据并重绘。"""
        self._points = points
        self.update()

    def paintEvent(self, event) -> None:  # pylint: disable=invalid-name,unused-argument
        """绘制柱状图与日期标签。"""
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        width = self.width()
        height = self.height()
        if not self._points:
            painter.setPen(QPen(QColor(theme.TEXT_TERTIARY)))
            painter.drawText(self.rect(), Qt.AlignCenter, "暂无趋势数据")
            return
        orders = [int(point["orders"]) for point in self._points]
        peak = max(orders) or 1
        slot = width / len(self._points)
        bar_width = min(36.0, slot * 0.5)
        baseline = height - 24
        for index, point in enumerate(self._points):
            value = int(point["orders"])
            bar_height = (baseline - 18) * value / peak
            left = slot * index + (slot - bar_width) / 2
            color = theme.PRIMARY if value == max(orders) else theme.PRIMARY_LIGHT
            painter.setBrush(QColor(color))
            painter.setPen(Qt.NoPen)
            painter.drawRoundedRect(
                int(left), int(baseline - bar_height), int(bar_width), int(bar_height), 4, 4
            )
            painter.setPen(QColor(theme.TEXT_SECONDARY))
            painter.drawText(
                int(slot * index), 12, int(slot), 16, Qt.AlignCenter, str(value)
            )
            painter.setPen(QColor(theme.TEXT_TERTIARY))
            label = str(point["date"])[5:]
            painter.drawText(
                int(slot * index), baseline + 4, int(slot), 16, Qt.AlignCenter, label
            )


class MerchantStatsPage(QWidget):
    """营业统计页。"""

    def __init__(self, services: object, session: Session) -> None:
        super().__init__()
        self._services = services
        self._session = session
        self._orders_value: QLabel
        self._revenue_value: QLabel
        self._avg_value: QLabel
        self._status_grid: QGridLayout
        self._chart: TrendChart
        self._top_table: QTableWidget
        self._build_ui()
        self.refresh()

    # ------------------------------------------------------------------
    # 布局
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        """指标卡 + 状态分布 + 趋势图 + 热销榜。"""
        self.setObjectName(theme.OBJECT_PAGE)
        layout = QVBoxLayout(self)
        margin = theme.PAGE_MARGIN
        layout.setContentsMargins(margin, margin, margin, margin)
        layout.setSpacing(theme.SPACING_LG)

        header = PageHeader("营业统计", "今日经营数据与近 7 日趋势")
        refresh = make_button("刷新", "outline", small=True)
        refresh.clicked.connect(self.refresh)
        header.add_action(refresh)
        layout.addWidget(header)

        cards = QHBoxLayout()
        cards.setSpacing(theme.SPACING_LG)
        self._orders_value = money_label("0")
        self._revenue_value = money_label("￥0.00")
        self._avg_value = money_label("￥0.00")
        for caption, value in (
            ("今日订单（单）", self._orders_value),
            ("今日营业额", self._revenue_value),
            ("客单价", self._avg_value),
        ):
            cards.addWidget(self._stat_card(caption, value), 1)
        layout.addLayout(cards)

        status_card = Card()
        status_card.body().addWidget(self._section_title("订单状态分布"))
        self._status_grid = QGridLayout()
        self._status_grid.setHorizontalSpacing(theme.SPACING_SM)
        self._status_grid.setVerticalSpacing(theme.SPACING_SM)
        status_card.body().addLayout(self._status_grid)
        layout.addWidget(status_card)

        trend_card = Card()
        trend_card.body().addWidget(self._section_title("近 7 日订单量"))
        self._chart = TrendChart()
        trend_card.body().addWidget(self._chart)
        layout.addWidget(trend_card)

        top_card = Card()
        top_card.body().addWidget(self._section_title("热销 Top5（已完成订单）"))
        self._top_table = make_table(["排名", "菜品", "销量", "销售额"])
        set_column_widths(self._top_table, [70, None, 90, 110])
        self._top_table.setMinimumHeight(200)
        top_card.body().addWidget(self._top_table)
        layout.addWidget(top_card)
        layout.addStretch(1)

    @staticmethod
    def _section_title(text: str) -> QLabel:
        """卡片小标题。"""
        label = QLabel(text)
        label.setObjectName(theme.OBJECT_SUBTITLE)
        return label

    @staticmethod
    def _stat_card(caption: str, value: QLabel) -> Card:
        """单个指标卡。"""
        card = Card()
        caption_label = QLabel(caption)
        caption_label.setObjectName(theme.OBJECT_CAPTION)
        card.body().addWidget(caption_label)
        card.body().addWidget(value)
        return card

    # ------------------------------------------------------------------
    # 数据
    # ------------------------------------------------------------------

    def refresh(self) -> None:
        """读取经营数据并刷新各区块。"""
        try:
            data = self._services.report.shop_dashboard(self._session)
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        self._orders_value.setText(str(data.get("today_orders", 0)))
        self._revenue_value.setText(format_money(int(data.get("today_revenue_cents", 0))))
        self._avg_value.setText(format_money(int(data.get("avg_order_cents", 0))))
        self._render_statuses(data.get("status_counts", {}))
        self._chart.set_points(list(data.get("trend", [])))
        self._render_top(list(data.get("top_dishes", [])))

    def _render_statuses(self, counts: object) -> None:
        """渲染 11 个状态徽标与数量。"""
        while self._status_grid.count():
            item = self._status_grid.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()
        mapping = counts if isinstance(counts, dict) else {}
        for index, (status, value) in enumerate(mapping.items()):
            holder = QWidget()
            row = QHBoxLayout(holder)
            row.setContentsMargins(0, 0, 0, 0)
            row.setSpacing(theme.SPACING_SM)
            row.addWidget(StatusBadge(str(status)))
            count = QLabel(f"{int(value)}")
            count.setObjectName(theme.OBJECT_MUTED)
            row.addWidget(count)
            row.addStretch(1)
            self._status_grid.addWidget(holder, index // 4, index % 4)

    def _render_top(self, dishes: list[dict[str, object]]) -> None:
        """渲染热销榜。"""
        table = self._top_table
        table.setRowCount(0)
        for row, dish in enumerate(dishes):
            table.insertRow(row)
            table.setItem(row, 0, make_cell(f"{row + 1}"))
            table.setItem(row, 1, make_cell(str(dish.get("name", ""))))
            table.setItem(row, 2, make_cell(str(dish.get("quantity", 0))))
            table.setItem(row, 3, make_cell(format_money(int(dish.get("revenue_cents", 0)))))
        if not dishes:
            table.setRowCount(1)
            table.setSpan(0, 0, 1, 4)
            table.setCellWidget(0, 0, EmptyState("暂无已完成订单", "完成订单后这里显示热销菜品"))
