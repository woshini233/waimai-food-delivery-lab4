"""通用界面组件：卡片、状态徽标、空态、表单行、Toast、确认框与表格工厂。

这些组件只依赖 ``PyQt5``、:mod:`waimai.ui.theme` 与领域层的金额格式化函数，
不包含任何业务规则；页面负责捕获 ``WaimaiError`` 后调用 :func:`toast` /
:func:`confirm` 把异常转成用户可读的提示（REQ-032：禁止只提示「失败」）。

QSS 已经定义了 ``QFrame#card``、``QLabel#statusBadge``、``QPushButton#primary``
等样式，本模块只负责设置 objectName 与布局，不在代码里重复写颜色。
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import datetime

from PyQt5.QtCore import QPoint, Qt, QTimer
from PyQt5.QtGui import QColor
from PyQt5.QtWidgets import (
    QFrame,
    QGraphicsDropShadowEffect,
    QHBoxLayout,
    QHeaderView,
    QInputDialog,
    QLabel,
    QLayout,
    QMessageBox,
    QPushButton,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from waimai.domain.rules import format_cents

from . import theme

#: Toast 的三种语义色：(背景色, 文字色)。
TOAST_COLORS: dict[str, tuple[str, str]] = {
    "info": (theme.INFO_BG, theme.INFO),
    "success": (theme.SUCCESS_BG, theme.SUCCESS),
    "error": (theme.DANGER_BG, theme.DANGER),
}


def format_money(cents: int) -> str:
    """整数分 → ``￥12.30``（与领域层 ``rules.format_cents`` 同一实现）。"""
    return format_cents(int(cents or 0))


def format_time(moment: datetime | None) -> str:
    """日期时间 → ``2026-11-10 18:02``；空值显示破折号。"""
    if moment is None:
        return "—"
    return moment.strftime("%Y-%m-%d %H:%M")


def format_short_time(moment: datetime | None) -> str:
    """日期时间 → ``11-10 18:02``（表格列较窄时使用）。"""
    if moment is None:
        return "—"
    return moment.strftime("%m-%d %H:%M")


def format_clock(moment: datetime | None) -> str:
    """日期时间 → ``18:02``（时间线节点使用）。"""
    if moment is None:
        return "—"
    return moment.strftime("%H:%M")


#: 操作日志内部动作码 → 中文展示名；未收录的原样回退。
ACTION_LABELS: dict[str, str] = {
    "dispute.raise": "上报纠纷",
    "dispute.judge": "纠纷裁决",
    "config.update": "修改参数",
    "refund.request": "申请退款",
    "refund.approve": "同意退款",
    "refund.reject": "驳回退款",
    "refund.arrive": "退款到账",
    "price.change.request": "发起改价",
    "price.change.confirm": "确认改价",
    "stock.replenish": "补货",
    "account.create": "开通账号",
    "account.disable": "停用账号",
    "account.enable": "启用账号",
}


def action_label(action: str) -> str:
    """把内部动作码翻译成中文，未知动作原样返回。"""
    if action in ACTION_LABELS:
        return ACTION_LABELS[action]
    if action.startswith("refund."):
        return "退款"
    return action


def apply_shadow(widget: QWidget, blur: int = theme.SHADOW_BLUR) -> None:
    """给控件加卡片阴影（QSS 不支持 box-shadow，只能用图形效果实现）。"""
    effect = QGraphicsDropShadowEffect(widget)
    effect.setBlurRadius(blur)
    effect.setOffset(theme.SHADOW_OFFSET_X, theme.SHADOW_OFFSET_Y)
    shadow_color = QColor(theme.SHADOW_COLOR)
    shadow_color.setAlpha(theme.SHADOW_ALPHA)
    effect.setColor(shadow_color)
    widget.setGraphicsEffect(effect)


def make_button(
    text: str, kind: str = "primary", *, small: bool = False
) -> QPushButton:
    """按设计规范创建按钮：primary / outline / danger / link / linkDanger。"""
    object_names = {
        "primary": theme.OBJECT_BUTTON_PRIMARY,
        "outline": theme.OBJECT_BUTTON_OUTLINE,
        "danger": theme.OBJECT_BUTTON_DANGER,
        "link": theme.OBJECT_BUTTON_LINK,
        "linkDanger": theme.OBJECT_BUTTON_LINK_DANGER,
    }
    button = QPushButton(text)
    button.setObjectName(object_names.get(kind, theme.OBJECT_BUTTON_PRIMARY))
    if kind in ("primary", "outline", "danger"):
        height = theme.BUTTON_HEIGHT_SM if small else theme.CONTROL_HEIGHT
        button.setFixedHeight(height)
    button.setCursor(Qt.PointingHandCursor)
    return button


class Card(QFrame):
    """白底圆角卡片，内部是一个可继续追加控件的垂直布局。"""

    def __init__(
        self,
        parent: QWidget | None = None,
        *,
        padding: int = theme.CARD_PADDING,
        spacing: int = theme.SPACING_MD,
        shadow: bool = False,
    ) -> None:
        super().__init__(parent)
        self.setObjectName(theme.OBJECT_CARD)
        self._body = QVBoxLayout(self)
        self._body.setContentsMargins(padding, padding, padding, padding)
        self._body.setSpacing(spacing)
        if shadow:
            apply_shadow(self)

    def body(self) -> QVBoxLayout:
        """返回卡片内容布局，供页面追加控件。"""
        return self._body


class StatusBadge(QLabel):
    """订单状态徽标：底色与文字色取自 :data:`theme.STATUS_COLORS`（11 种状态）。"""

    def __init__(self, status: str = "", parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName(theme.OBJECT_STATUS_BADGE)
        self.setAlignment(Qt.AlignCenter)
        self.setFixedHeight(theme.BADGE_HEIGHT)
        if status:
            self.set_status(status)

    def set_status(self, status: str) -> None:
        """切换到某个订单状态的颜色；未知状态回退到中性灰。"""
        background, foreground = theme.STATUS_COLORS.get(
            status, (theme.NEUTRAL_BG, theme.NEUTRAL)
        )
        self.setText(status)
        self.setStyleSheet(
            f"background-color: {background};"
            f" color: {foreground};"
            f" border-radius: {theme.RADIUS_BADGE}px;"
        )


class EmptyState(QWidget):
    """空态占位：标题 + 说明 + 可选操作按钮（REQ-025 无匹配数据时显示空态）。"""

    def __init__(
        self,
        title: str = "暂无数据",
        hint: str = "",
        parent: QWidget | None = None,
        *,
        action_text: str = "",
        on_action: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(parent)
        layout = QVBoxLayout(self)
        layout.setAlignment(Qt.AlignCenter)
        layout.setSpacing(theme.SPACING_SM)
        mark = QLabel("○")
        mark.setAlignment(Qt.AlignCenter)
        mark.setStyleSheet(
            f"color: {theme.TEXT_DISABLED}; font-size: 40px; background: transparent;"
        )
        self.title_label = QLabel(title)
        self.title_label.setObjectName(theme.OBJECT_SUBTITLE)
        self.title_label.setAlignment(Qt.AlignCenter)
        self.hint_label = QLabel(hint)
        self.hint_label.setObjectName(theme.OBJECT_CAPTION)
        self.hint_label.setAlignment(Qt.AlignCenter)
        self.hint_label.setWordWrap(True)
        self.hint_label.setVisible(bool(hint))
        layout.addWidget(mark)
        layout.addWidget(self.title_label)
        layout.addWidget(self.hint_label)
        if action_text and on_action is not None:
            action = make_button(action_text, "outline")
            action.clicked.connect(on_action)
            layout.addWidget(action, 0, Qt.AlignCenter)


class FormRow(QWidget):
    """表单行：左侧标签 + 右侧输入控件 + 下方提示/错误文案。"""

    def __init__(
        self,
        label: str,
        field: QWidget,
        hint: str = "",
        parent: QWidget | None = None,
        *,
        label_width: int = 96,
    ) -> None:
        super().__init__(parent)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(theme.SPACING_XS)
        row = QHBoxLayout()
        row.setSpacing(theme.SPACING_MD)
        self._label = QLabel(label)
        self._label.setObjectName(theme.OBJECT_MUTED)
        self._label.setFixedWidth(label_width)
        self._label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self._field = field
        row.addWidget(self._label)
        row.addWidget(field, 1)
        outer.addLayout(row)
        self._hint = QLabel(hint)
        self._hint.setObjectName(theme.OBJECT_CAPTION)
        self._hint.setWordWrap(True)
        self._hint.setVisible(bool(hint))
        self._error = QLabel("")
        self._error.setStyleSheet(f"color: {theme.DANGER}; font-size: 12px;")
        self._error.setWordWrap(True)
        self._error.setVisible(False)
        for note in (self._hint, self._error):
            note.setContentsMargins(label_width + theme.SPACING_MD, 0, 0, 0)
            outer.addWidget(note)

    def field(self) -> QWidget:
        """返回本行绑定的输入控件。"""
        return self._field

    def set_error(self, message: str) -> None:
        """显示红色校验错误，并隐藏提示文案。"""
        self._error.setText(message)
        self._error.setVisible(True)
        self._hint.setVisible(False)

    def clear_error(self) -> None:
        """清除校验错误并恢复提示文案。"""
        self._error.clear()
        self._error.setVisible(False)
        self._hint.setVisible(bool(self._hint.text()))


class PageHeader(QWidget):
    """页面标题区：标题 + 副标题 + 右侧操作按钮容器。"""

    def __init__(
        self, title: str, subtitle: str = "", parent: QWidget | None = None
    ) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(theme.SPACING_MD)
        texts = QVBoxLayout()
        texts.setSpacing(theme.SPACING_XS)
        self.title_label = QLabel(title)
        self.title_label.setObjectName(theme.OBJECT_TITLE)
        texts.addWidget(self.title_label)
        self.subtitle_label = QLabel(subtitle)
        self.subtitle_label.setObjectName(theme.OBJECT_CAPTION)
        self.subtitle_label.setVisible(bool(subtitle))
        texts.addWidget(self.subtitle_label)
        self.actions = QHBoxLayout()
        self.actions.setSpacing(theme.SPACING_SM)
        row.addLayout(texts, 1)
        row.addLayout(self.actions)

    def add_action(self, widget: QWidget) -> None:
        """把按钮追加到标题右侧。"""
        self.actions.addWidget(widget)


class Toast(QWidget):
    """轻量非模态提示：显示在父窗口顶部中央，约 2.2 秒后自动消失。"""

    def __init__(
        self, parent: QWidget, message: str, kind: str = "info"
    ) -> None:
        super().__init__(parent, Qt.ToolTip | Qt.FramelessWindowHint)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self.setAttribute(Qt.WA_TranslucentBackground)
        background, foreground = TOAST_COLORS.get(kind, TOAST_COLORS["info"])
        label = QLabel(message, self)
        label.setStyleSheet(
            f"background-color: {background};"
            f" color: {foreground};"
            f" border: 1px solid {foreground};"
            f" border-radius: {theme.RADIUS_CONTROL}px;"
            " padding: 10px 18px; font-size: 14px;"
        )
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(label)
        self.adjustSize()

    def place(self) -> None:
        """把自己摆到父控件顶部居中位置。"""
        parent = self.parentWidget()
        if parent is None:
            return
        anchor = parent.mapToGlobal(QPoint(parent.width() // 2, 24))
        self.move(anchor.x() - self.width() // 2, anchor.y())


def toast(
    parent: QWidget, message: str, kind: str = "info", duration_ms: int = 2200
) -> None:
    """在父窗口顶部弹出一条非阻塞提示（错误用 ``kind="error"``）。"""
    if parent is None:
        return
    window = Toast(parent, message, kind)
    window.place()
    window.show()
    window.raise_()
    holder = parent.__dict__.setdefault("_active_toasts", [])
    holder.append(window)

    def _cleanup() -> None:
        window.close()
        if window in holder:
            holder.remove(window)

    QTimer.singleShot(duration_ms, _cleanup)


def confirm(
    parent: QWidget,
    title: str,
    text: str,
    *,
    ok_text: str = "确定",
    danger: bool = False,
) -> bool:
    """二次确认框；取消是默认按钮，避免误触（取消订单 / 拒单 / 退款等场景）。"""
    box = QMessageBox(parent)
    box.setWindowTitle(title)
    box.setText(text)
    box.setIcon(QMessageBox.Warning if danger else QMessageBox.Question)
    cancel = box.addButton("取消", QMessageBox.RejectRole)
    box.addButton(ok_text, QMessageBox.AcceptRole)
    box.setDefaultButton(cancel)
    box.exec_()
    return box.clickedButton() is not cancel


def ask_text(
    parent: QWidget, title: str, label: str, *, multiline: bool = False
) -> str | None:
    """弹窗收集一段文字（拒单原因、退款理由等）；取消返回 ``None``。"""
    if multiline:
        text, accepted = QInputDialog.getMultiLineText(parent, title, label)
    else:
        text, accepted = QInputDialog.getText(parent, title, label)
    if not accepted:
        return None
    return text.strip()


def make_table(headers: list[str], *, stretch_column: int = -1) -> QTableWidget:
    """统一表格：行高 40、单行选择、不可编辑、交替行底色、末列自适应。

    统一关闭横向滚动条并禁止单元格换行（超长文本以省略号截断），页面再用
    :func:`set_column_widths` 指定各列宽度，避免列被挤成竖排或按钮被裁切。
    """
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.verticalHeader().setVisible(False)
    table.verticalHeader().setDefaultSectionSize(theme.TABLE_ROW_HEIGHT)
    table.setSelectionBehavior(QTableWidget.SelectRows)
    table.setSelectionMode(QTableWidget.SingleSelection)
    table.setEditTriggers(QTableWidget.NoEditTriggers)
    table.setAlternatingRowColors(True)
    table.setShowGrid(False)
    table.setWordWrap(False)
    table.setTextElideMode(Qt.ElideRight)
    table.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
    table.setVerticalScrollMode(QTableWidget.ScrollPerPixel)
    header = table.horizontalHeader()
    header.setDefaultAlignment(Qt.AlignLeft | Qt.AlignVCenter)
    header.setStretchLastSection(True)
    if stretch_column >= 0:
        header.setSectionResizeMode(stretch_column, QHeaderView.Stretch)
    return table


def set_column_widths(table: QTableWidget, widths: list[int | None]) -> None:
    """按列设置宽度：整数为固定像素，``None`` 表示占用剩余空间。"""
    header = table.horizontalHeader()
    header.setStretchLastSection(False)
    for index, width in enumerate(widths):
        if index >= table.columnCount():
            break
        if width is None:
            header.setSectionResizeMode(index, QHeaderView.Stretch)
        else:
            header.setSectionResizeMode(index, QHeaderView.Fixed)
            table.setColumnWidth(index, width)


def fit_table_height(table: QTableWidget, rows: int) -> None:
    """按行数把表格固定为合适高度，避免表格内部出现纵向滚动条。"""
    header_height = table.horizontalHeader().height() or theme.TABLE_ROW_HEIGHT
    table.setFixedHeight(header_height + max(1, rows) * theme.TABLE_ROW_HEIGHT + 2)


def make_cell(text: str, *, align: int = Qt.AlignLeft | Qt.AlignVCenter) -> QTableWidgetItem:
    """构造一个只读表格单元格。"""
    item = QTableWidgetItem(text)
    item.setFlags(item.flags() & ~Qt.ItemIsEditable)
    item.setTextAlignment(int(align))
    return item


def clear_table(table: QTableWidget) -> None:
    """清空表格所有行。"""
    table.setRowCount(0)


def clear_layout(layout: QLayout) -> None:
    """清空布局：立即隐藏并卸下子控件，避免旧内容在重绘前残留。"""
    while layout.count():
        item = layout.takeAt(0)
        if item is None:
            continue
        widget = item.widget()
        if widget is not None:
            widget.hide()
            widget.setParent(None)
            widget.deleteLater()
            continue
        child = item.layout()
        if child is not None:
            clear_layout(child)
            child.deleteLater()


def money_label(text: str = "") -> QLabel:
    """金额标签：20px 主色加粗（卡片右下角实付金额使用）。"""
    label = QLabel(text)
    label.setStyleSheet(
        f"color: {theme.PRIMARY_STRONG}; font-size: {theme.FONT_SIZE_XL}px;"
        " font-weight: 600; background: transparent;"
    )
    return label
