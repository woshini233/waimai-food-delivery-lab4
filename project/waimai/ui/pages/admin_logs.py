"""管理端操作日志：按操作人与动作筛选，查看订单状态流转与失败留痕。

服务层 ``report.operation_logs`` 只接受 actor_id / action / target_type / limit，
因此界面不提供按订单号筛选（订单相关记录可在订单详情时间线中查看）。
"""

from __future__ import annotations

from PyQt5.QtWidgets import (
    QComboBox,
    QHBoxLayout,
    QLineEdit,
    QSpinBox,
    QTableWidget,
    QVBoxLayout,
    QWidget,
)

from waimai.domain.entities import OperationLog, Session
from waimai.domain.errors import WaimaiError

from .. import theme
from ..widgets import (
    Card,
    EmptyState,
    PageHeader,
    action_label,
    format_time,
    make_button,
    make_cell,
    make_table,
    set_column_widths,
    toast,
)

ACTION_OPTIONS = [
    "全部动作",
    "登录",
    "下单",
    "支付",
    "接单",
    "拒单",
    "标记制作完成",
    "申请退款",
    "同意退款",
    "纠纷处理",
    "库存修改",
    "补货",
    "改价",
    "账号开通",
    "账号停用",
]
DEFAULT_LIMIT = 200


class AdminLogsPage(QWidget):
    """操作日志页。"""

    def __init__(self, services: object, session: Session) -> None:
        super().__init__()
        self._services = services
        self._session = session
        self._actor: QLineEdit
        self._action: QComboBox
        self._limit: QSpinBox
        self._table: QTableWidget
        self._build_ui()
        self.refresh()

    # ------------------------------------------------------------------
    # 布局
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        """筛选条 + 日志表格。"""
        self.setObjectName(theme.OBJECT_PAGE)
        layout = QVBoxLayout(self)
        margin = theme.PAGE_MARGIN
        layout.setContentsMargins(margin, margin, margin, margin)
        layout.setSpacing(theme.SPACING_LG)

        header = PageHeader("操作日志", "平台全量操作留痕；商家与顾客只能查看范围内的记录")
        refresh = make_button("查询", "primary", small=True)
        refresh.clicked.connect(self.refresh)
        header.add_action(refresh)
        layout.addWidget(header)

        card = Card()
        filters = QHBoxLayout()
        filters.setSpacing(theme.SPACING_SM)
        self._actor = QLineEdit()
        self._actor.setPlaceholderText("操作人 ID（可留空）")
        self._actor.returnPressed.connect(self.refresh)
        self._action = QComboBox()
        for label in ACTION_OPTIONS:
            self._action.addItem(label)
        self._limit = QSpinBox()
        self._limit.setRange(20, 500)
        self._limit.setValue(DEFAULT_LIMIT)
        self._limit.setPrefix("最多 ")
        self._limit.setSuffix(" 条")
        self._limit.setButtonSymbols(QSpinBox.NoButtons)
        self._limit.setFixedWidth(110)
        filters.addWidget(self._actor, 1)
        filters.addWidget(self._action)
        filters.addWidget(self._limit)
        card.body().addLayout(filters)
        self._table = make_table(
            ["时间", "操作人", "角色", "动作", "对象", "状态变化", "说明", "结果"]
        )
        set_column_widths(
            self._table, [140, 100, 80, 110, 140, 150, None, 70]
        )
        card.body().addWidget(self._table)
        layout.addWidget(card, 1)

    # ------------------------------------------------------------------
    # 数据
    # ------------------------------------------------------------------

    def refresh(self) -> None:
        """按筛选条件查询日志。"""
        actor = self._actor.text().strip()
        action = "" if self._action.currentText() == "全部动作" else self._action.currentText()
        try:
            logs = list(
                self._services.report.operation_logs(
                    self._session,
                    actor_id=actor,
                    action=action,
                    limit=self._limit.value(),
                )
            )
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        self._fill_table(logs)

    def _fill_table(self, logs: list[OperationLog]) -> None:
        """渲染日志表格。"""
        table = self._table
        table.setRowCount(0)
        for row, log in enumerate(logs):
            table.insertRow(row)
            table.setItem(row, 0, make_cell(format_time(log.created_at)))
            table.setItem(row, 1, make_cell(log.actor_id))
            table.setItem(row, 2, make_cell(log.actor_role.value))
            table.setItem(row, 3, make_cell(action_label(log.action)))
            target = f"{log.target_type} {log.target_id}".strip()
            table.setItem(row, 4, make_cell(target))
            table.setItem(row, 5, make_cell(self._state_change(log)))
            table.setItem(row, 6, make_cell(log.detail))
            table.setItem(row, 7, make_cell("成功" if log.success else "失败"))
        if not logs:
            table.setRowCount(1)
            table.setRowHeight(0, 150)
            table.setSpan(0, 0, 1, 8)
            table.setCellWidget(0, 0, EmptyState("没有匹配的日志", "调整操作人或动作后重试"))

    @staticmethod
    def _state_change(log: OperationLog) -> str:
        """拼「前状态 → 后状态」。"""
        if not log.before_state and not log.after_state:
            return "—"
        before = log.before_state or "—"
        after = log.after_state or "—"
        return f"{before} → {after}"
