"""管理端系统参数：待支付超时、接单超时与自动完成时限。

三项参数均限制在固定区间内（服务层二次校验并拒绝越界值），保存后立即生效，
影响后续订单的超时判定与自动完成。
"""

from __future__ import annotations

from PyQt5.QtWidgets import (
    QLabel,
    QSpinBox,
    QVBoxLayout,
    QWidget,
)

from waimai.domain.entities import Session, SystemConfig
from waimai.domain.errors import WaimaiError

from .. import theme
from ..widgets import (
    Card,
    FormRow,
    PageHeader,
    make_button,
    toast,
)

PARAM_SPECS: list[tuple[str, str, int, int, str]] = [
    ("order.pay_timeout_minutes", "待支付超时", 5, 60, "分钟"),
    ("order.accept_timeout_minutes", "接单超时", 5, 60, "分钟"),
    ("order.auto_complete_hours", "送达后自动完成", 2, 72, "小时"),
]


class AdminConfigPage(QWidget):
    """系统参数页。"""

    def __init__(self, services: object, session: Session) -> None:
        super().__init__()
        self._services = services
        self._session = session
        self._spins: dict[str, QSpinBox] = {}
        self._build_ui()
        self.refresh()

    # ------------------------------------------------------------------
    # 布局
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        """三行参数 + 保存按钮。"""
        self.setObjectName(theme.OBJECT_PAGE)
        layout = QVBoxLayout(self)
        margin = theme.PAGE_MARGIN
        layout.setContentsMargins(margin, margin, margin, margin)
        layout.setSpacing(theme.SPACING_LG)

        header = PageHeader("系统参数", "修改后立即生效，仅影响之后产生的超时与自动完成判定")
        save = make_button("保存参数", "primary", small=True)
        save.clicked.connect(self._on_save)
        header.add_action(save)
        layout.addWidget(header)

        card = Card()
        card.body().addWidget(self._hint("越界保存会被拒绝；参数变更写入操作日志"))
        for key, title, low, high, unit in PARAM_SPECS:
            spin = QSpinBox()
            spin.setRange(low, high)
            spin.setSuffix(f" {unit}")
            self._spins[key] = spin
            hint = f"可配置 {low}~{high} {unit}"
            card.body().addWidget(FormRow(title, spin, hint))
        layout.addWidget(card)
        layout.addStretch(1)

    @staticmethod
    def _hint(text: str) -> QLabel:
        """参数说明行。"""
        label = QLabel(text)
        label.setObjectName(theme.OBJECT_MUTED)
        label.setWordWrap(True)
        return label

    # ------------------------------------------------------------------
    # 数据
    # ------------------------------------------------------------------

    def refresh(self) -> None:
        """读取当前配置填充输入框。"""
        try:
            configs = list(self._services.config.all_configs(self._session))
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        by_key = {config.key: config for config in configs}
        for key, _title, low, high, _unit in PARAM_SPECS:
            spin = self._spins[key]
            config: SystemConfig | None = by_key.get(key)
            if config is None:
                continue
            spin.setRange(min(low, config.value), max(high, config.value))
            spin.setValue(config.value)

    def _on_save(self) -> None:
        """逐项保存参数，失败时提示具体项。"""
        for key, title, _low, _high, _unit in PARAM_SPECS:
            value = self._spins[key].value()
            try:
                self._services.config.update(self._session, key, value)
            except WaimaiError as exc:
                toast(self.window(), f"{title}：{exc.message}", "error")
                return
        toast(self.window(), "系统参数已保存并生效", "success")
        self.refresh()
