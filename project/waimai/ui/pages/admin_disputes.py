"""管理端纠纷处理：查看待处理纠纷并裁决责任方、追偿金额与平台补贴。

纠纷由配送失败或售后升级产生；裁决后写入 DisputeRecord 并记操作日志。
补偿金额不能超过订单实付金额（服务层兜底校验，界面先给出上限提示）。
"""

from __future__ import annotations

from PyQt5.QtCore import Qt
from PyQt5.QtWidgets import (
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QTableWidget,
    QTabBar,
    QVBoxLayout,
    QWidget,
)

from waimai.domain.entities import DisputeRecord, Session
from waimai.domain.enums import DisputeLiableParty
from waimai.domain.errors import WaimaiError

from .. import theme
from ..widgets import (
    Card,
    EmptyState,
    FormRow,
    PageHeader,
    StatusBadge,
    format_money,
    make_button,
    make_cell,
    make_table,
    set_column_widths,
    toast,
)

LIABLE_OPTIONS = [
    ("配送员责任", DisputeLiableParty.COURIER),
    ("顾客责任", DisputeLiableParty.CUSTOMER),
    ("商家责任", DisputeLiableParty.MERCHANT),
    ("双方无责 / 平台承担", DisputeLiableParty.PLATFORM),
]


class JudgeDialog(QDialog):
    """纠纷裁决对话框。"""

    def __init__(
        self,
        dispute: DisputeRecord,
        payable_cents: int,
        parent: QWidget | None = None,
    ) -> None:
        """构造责任方 / 追偿 / 补贴 / 备注表单。"""
        super().__init__(parent)
        self.setWindowTitle(f"裁决纠纷 {dispute.dispute_id}")
        self.setMinimumWidth(460)
        info = QLabel(
            f"订单 {dispute.order_id} · {dispute.dispute_type} · 实付 {format_money(payable_cents)}\n"
            f"纠纷说明：{dispute.reason}"
        )
        info.setObjectName(theme.OBJECT_MUTED)
        info.setWordWrap(True)

        self._liable = QComboBox()
        for label, party in LIABLE_OPTIONS:
            self._liable.addItem(label, party)
        self._compensation = QDoubleSpinBox()
        self._compensation.setRange(0, payable_cents / 100)
        self._compensation.setDecimals(2)
        self._compensation.setPrefix("￥")
        self._subsidy = QDoubleSpinBox()
        self._subsidy.setRange(0, payable_cents / 100)
        self._subsidy.setDecimals(2)
        self._subsidy.setPrefix("￥")
        self._note = QLineEdit()
        self._note.setPlaceholderText("裁决依据，如：核实骑手超时 42 分钟")

        layout = QVBoxLayout(self)
        layout.setContentsMargins(20, 20, 20, 20)
        layout.setSpacing(theme.SPACING_MD)
        layout.addWidget(info)
        layout.addWidget(FormRow("责任方", self._liable))
        layout.addWidget(FormRow("追偿金额", self._compensation, "从责任方账户扣除"))
        layout.addWidget(FormRow("平台补贴", self._subsidy))
        layout.addWidget(FormRow("裁决说明", self._note, "必填，写入纠纷与操作日志"))
        buttons = QDialogButtonBox(QDialogButtonBox.Cancel | QDialogButtonBox.Ok, self)
        buttons.button(QDialogButtonBox.Ok).setText("确认判定")
        buttons.button(QDialogButtonBox.Cancel).setText("取消")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self) -> tuple[DisputeLiableParty, int, int, str]:
        """返回 (责任方, 追偿分, 补贴分, 说明)。"""
        return (
            self._liable.currentData(),
            int(round(self._compensation.value() * 100)),
            int(round(self._subsidy.value() * 100)),
            self._note.text().strip(),
        )


class AdminDisputesPage(QWidget):
    """纠纷处理页。"""

    def __init__(self, services: object, session: Session) -> None:
        super().__init__()
        self._services = services
        self._session = session
        self._tab: QTabBar
        self._table: QTableWidget
        self._build_ui()
        self.refresh()

    # ------------------------------------------------------------------
    # 布局
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        """页签 + 纠纷表格。"""
        self.setObjectName(theme.OBJECT_PAGE)
        layout = QVBoxLayout(self)
        margin = theme.PAGE_MARGIN
        layout.setContentsMargins(margin, margin, margin, margin)
        layout.setSpacing(theme.SPACING_LG)

        header = PageHeader("纠纷处理", "配送失败与售后升级的核实、责任判定与追偿")
        refresh = make_button("刷新", "outline", small=True)
        refresh.clicked.connect(self.refresh)
        header.add_action(refresh)
        layout.addWidget(header)

        self._tab = QTabBar()
        self._tab.setDrawBase(False)
        for label in ("待处理", "已处理"):
            self._tab.addTab(label)
        self._tab.currentChanged.connect(lambda _index: self.refresh())
        layout.addWidget(self._tab)

        card = Card()
        self._table = make_table(
            ["纠纷号", "订单号", "类型", "责任方", "追偿", "补贴", "状态", "说明", "操作"]
        )
        set_column_widths(self._table, [70, 170, 90, 80, 90, 90, 80, None, 80])
        self._table.setSelectionBehavior(QTableWidget.SelectRows)
        card.body().addWidget(self._table)
        layout.addWidget(card, 1)

    # ------------------------------------------------------------------
    # 数据
    # ------------------------------------------------------------------

    def refresh(self) -> None:
        """按页签加载纠纷列表。"""
        status = "待处理" if self._tab.currentIndex() == 0 else "已处理"
        try:
            disputes = list(self._services.aftersale.list_disputes(self._session, status=status))
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        self._fill_table(disputes)

    def _fill_table(self, disputes: list[DisputeRecord]) -> None:
        """渲染纠纷表格与操作按钮。"""
        table = self._table
        table.setRowCount(0)
        for row, dispute in enumerate(disputes):
            table.insertRow(row)
            table.setItem(row, 0, make_cell(dispute.dispute_id))
            table.setItem(row, 1, make_cell(dispute.order_id))
            table.setItem(row, 2, make_cell(dispute.dispute_type))
            table.setItem(
                row, 3, make_cell(dispute.liable_party.value if dispute.liable_party else "—")
            )
            table.setItem(
                row,
                4,
                make_cell(
                    format_money(dispute.compensation_cents),
                    align=Qt.AlignRight | Qt.AlignVCenter,
                ),
            )
            table.setItem(
                row,
                5,
                make_cell(
                    format_money(dispute.subsidy_cents),
                    align=Qt.AlignRight | Qt.AlignVCenter,
                ),
            )
            holder = QWidget()
            holder_layout = QHBoxLayout(holder)
            holder_layout.setContentsMargins(0, 0, 0, 0)
            holder_layout.addWidget(StatusBadge(dispute.status))
            holder_layout.addStretch(1)
            table.setCellWidget(row, 6, holder)
            reason_cell = make_cell(dispute.reason or "—")
            reason_cell.setToolTip(dispute.reason or "")
            table.setItem(row, 7, reason_cell)
            if dispute.status != "已处理":
                judge = make_button("裁决", "primary", small=True)
                judge.clicked.connect(
                    lambda _checked=False, item=dispute: self._on_judge(item)
                )
                table.setCellWidget(row, 8, judge)
        if not disputes:
            table.setRowCount(1)
            table.setRowHeight(0, 200)
            table.setSpan(0, 0, 1, 9)
            table.setCellWidget(0, 0, EmptyState("没有纠纷记录", "配送失败与售后升级会产生纠纷"))

    # ------------------------------------------------------------------
    # 操作
    # ------------------------------------------------------------------

    def _on_judge(self, dispute: DisputeRecord) -> None:
        """打开裁决对话框并提交。"""
        try:
            detail = self._services.order.detail(self._session, dispute.order_id)
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        dialog = JudgeDialog(dispute, detail.order.payable_cents, self)
        if dialog.exec_() != QDialog.Accepted:
            return
        liable, compensation, subsidy, note = dialog.values()
        if not note:
            toast(self.window(), "请填写裁决说明", "error")
            return
        try:
            self._services.aftersale.judge_dispute(
                self._session,
                dispute.dispute_id,
                liable,
                compensation,
                subsidy,
                note,
            )
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        toast(self.window(), "纠纷已裁决", "success")
        self.refresh()
