"""商家店铺设置：店名、地址、简介、营业时间与营业开关。

说明：实体 ``Shop`` 没有电话 / 配送费 / 包装费字段，服务层也未暴露修改入口，
因此这三项在本页只读展示（配送费与包装费由平台统一定价），避免界面给出
无法保存的输入框。
"""

from __future__ import annotations

from PyQt5.QtCore import QTime
from PyQt5.QtWidgets import (
    QCheckBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QTimeEdit,
    QVBoxLayout,
    QWidget,
)

from waimai.domain.entities import Session, Shop
from waimai.domain.errors import WaimaiError

from .. import theme
from ..widgets import (
    Card,
    FormRow,
    PageHeader,
    format_money,
    make_button,
    toast,
)


class MerchantShopPage(QWidget):
    """店铺设置页。"""

    def __init__(self, services: object, session: Session) -> None:
        super().__init__()
        self._services = services
        self._session = session
        self._shop: Shop | None = None
        self._name: QLineEdit
        self._address: QLineEdit
        self._description: QLineEdit
        self._open_time: QTimeEdit
        self._close_time: QTimeEdit
        self._open_box: QCheckBox
        self._fees: QLabel
        self._build_ui()
        self.refresh()

    # ------------------------------------------------------------------
    # 布局
    # ------------------------------------------------------------------

    def _build_ui(self) -> None:
        """表单卡片 + 只读信息。"""
        self.setObjectName(theme.OBJECT_PAGE)
        layout = QVBoxLayout(self)
        margin = theme.PAGE_MARGIN
        layout.setContentsMargins(margin, margin, margin, margin)
        layout.setSpacing(theme.SPACING_LG)

        header = PageHeader("店铺设置", "店铺信息与营业时间；停止营业后顾客端不能下单")
        save = make_button("保存设置", "primary", small=True)
        save.clicked.connect(self._on_save)
        header.add_action(save)
        layout.addWidget(header)

        card = Card()
        self._name = QLineEdit()
        self._address = QLineEdit()
        self._description = QLineEdit()
        self._open_time = self._time_edit("09:00")
        self._close_time = self._time_edit("21:00")
        self._open_box = QCheckBox("营业中")
        self._fees = QLabel("")
        self._fees.setObjectName(theme.OBJECT_MUTED)
        card.body().addWidget(FormRow("店铺名称", self._name))
        card.body().addWidget(FormRow("店铺地址", self._address))
        card.body().addWidget(FormRow("店铺简介", self._description))
        time_row = QHBoxLayout()
        time_row.setSpacing(theme.SPACING_SM)
        time_row.addWidget(self._open_time)
        time_row.addWidget(QLabel("至"))
        time_row.addWidget(self._close_time)
        time_row.addStretch(1)
        card.body().addWidget(FormRow("营业时间", self._make_holder(time_row)))
        card.body().addWidget(FormRow("营业状态", self._open_box))
        card.body().addWidget(self._fees)
        layout.addWidget(card)

        read_only = Card()
        read_only.body().addWidget(self._caption("以下信息由平台维护，本页只读"))
        self._owner = QLabel("")
        self._owner.setObjectName(theme.OBJECT_MUTED)
        read_only.body().addWidget(self._owner)
        layout.addWidget(read_only)
        layout.addStretch(1)

    @staticmethod
    def _time_edit(text: str) -> QTimeEdit:
        """构造 HH:mm 时间控件。"""
        edit = QTimeEdit()
        edit.setDisplayFormat("HH:mm")
        edit.setTime(QTime.fromString(text, "HH:mm"))
        return edit

    @staticmethod
    def _make_holder(inner: QHBoxLayout) -> QWidget:
        """把布局包成控件，便于放进 FormRow。"""
        holder = QWidget()
        holder.setLayout(inner)
        return holder

    @staticmethod
    def _caption(text: str) -> QLabel:
        """说明文字。"""
        label = QLabel(text)
        label.setObjectName(theme.OBJECT_CAPTION)
        return label

    # ------------------------------------------------------------------
    # 数据与保存
    # ------------------------------------------------------------------

    def refresh(self) -> None:
        """读取店铺信息填充表单。"""
        try:
            self._shop = self._services.catalog.my_shop(self._session)
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        shop = self._shop
        self._name.setText(shop.name)
        self._address.setText(shop.address)
        self._description.setText(shop.description)
        self._open_time.setTime(QTime.fromString(shop.open_time, "HH:mm"))
        self._close_time.setTime(QTime.fromString(shop.close_time, "HH:mm"))
        self._open_box.setChecked(shop.is_open)
        self._fees.setText(
            f"配送费 {format_money(shop.delivery_fee_cents)} · "
            f"打包费 {format_money(shop.packing_fee_cents)} · "
            f"起送价 {format_money(shop.min_order_cents)}"
        )
        self._owner.setText(f"店铺编号 {shop.shop_id} · 账号 {self._session.phone}")

    def _on_save(self) -> None:
        """保存店铺信息与营业状态。"""
        name = self._name.text().strip()
        address = self._address.text().strip()
        if not name or not address:
            toast(self.window(), "店铺名称与地址不能为空", "error")
            return
        open_time = self._open_time.time().toString("HH:mm")
        close_time = self._close_time.time().toString("HH:mm")
        try:
            self._services.catalog.update_shop(
                self._session,
                name=name,
                address=address,
                description=self._description.text().strip(),
                open_time=open_time,
                close_time=close_time,
            )
            self._services.catalog.set_shop_open(
                self._session, self._open_box.isChecked()
            )
        except WaimaiError as exc:
            toast(self.window(), exc.message, "error")
            return
        toast(self.window(), "店铺设置已保存", "success")
        self.refresh()
