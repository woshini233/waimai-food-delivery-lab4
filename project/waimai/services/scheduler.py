"""定时任务调度（M7 支撑）：超时未支付取消、超时无骑手提醒、送达自动完成（REQ-021~024）。

设计要点：

* 桌面上由 Qt 的 ``QTimer`` 每 60 秒调用一次 :meth:`TimerScheduler.scan`；
  测试中可直接传入固定的 ``now``，无需真实等待。
* 三个超时阈值全部来自 ``system_config``（15/15/24，可在管理端调整），
  每次扫描重新读取，配置改动即时生效。
* 每个订单独立捕获 :class:`~waimai.domain.errors.WaimaiError`，单个失败不会
  影响同一轮其它订单；返回值是给界面 Toast / 日志的中文说明列表。
"""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from ..data.repositories import ConfigRepository, OrderRepository
from ..domain.config_spec import (
    ACCEPT_TIMEOUT_KEY,
    AUTO_COMPLETE_KEY,
    PAY_TIMEOUT_KEY,
)
from ..domain.enums import OrderEvent
from ..domain.errors import WaimaiError
from ..infra.clock import Clock
from .flow_service import OrderFlowService

#: 界面提示的默认扫描间隔（毫秒）。
DEFAULT_INTERVAL_MS = 60_000


class TimerScheduler:
    """三个超时任务的调度器（状态变更仍统一走 ``OrderFlowService``）。"""

    def __init__(
        self,
        orders: OrderRepository,
        configs: ConfigRepository,
        flow: OrderFlowService,
        clock: Clock,
    ) -> None:
        self._orders = orders
        self._configs = configs
        self._flow = flow
        self._clock = clock
        self._timer: Any = None

    # ---- 单轮扫描 ----

    def scan(self, now: datetime | None = None) -> list[str]:
        """执行一轮扫描，返回本轮发生的中文说明（成功与失败都会列出）。"""
        moment = now or self._clock.now()
        messages: list[str] = []
        messages.extend(self._scan_unpaid(moment))
        messages.extend(self._scan_no_courier(moment))
        messages.extend(self._scan_auto_complete(moment))
        return messages

    def _scan_unpaid(self, moment: datetime) -> list[str]:
        """待支付超时：S1→S8 并回补库存（操作人为系统）。"""
        minutes = self._configs.get_int(PAY_TIMEOUT_KEY, 15)
        messages: list[str] = []
        for order in self._orders.list_pending_pay(moment):
            note = f"待支付超过 {minutes} 分钟，系统自动取消"
            try:
                self._flow.transition(
                    order.order_id, OrderEvent.TIMEOUT_UNPAID, None, note=note
                )
            except WaimaiError as exc:
                messages.append(f"订单 {order.order_id} 超时取消失败：{exc}")
            else:
                messages.append(f"订单 {order.order_id} 待支付超时，已取消并回补库存")
        return messages

    def _scan_no_courier(self, moment: datetime) -> list[str]:
        """超时无骑手：S4 自环，只提醒商家，不改变订单状态。"""
        minutes = self._configs.get_int(ACCEPT_TIMEOUT_KEY, 15)
        deadline = moment - timedelta(minutes=minutes)
        messages: list[str] = []
        for order in self._orders.list_dispatch_timeout(deadline):
            note = f"超过 {minutes} 分钟仍无骑手接单，请商家处理"
            try:
                self._flow.transition(
                    order.order_id, OrderEvent.TIMEOUT_NO_COURIER, None, note=note
                )
            except WaimaiError as exc:
                messages.append(f"订单 {order.order_id} 骑手超时提醒失败：{exc}")
            else:
                messages.append(f"订单 {order.order_id} 超时无骑手，已提醒商家")
        return messages

    def _scan_auto_complete(self, moment: datetime) -> list[str]:
        """送达超时自动完成：S6→S7。"""
        hours = self._configs.get_int(AUTO_COMPLETE_KEY, 24)
        deadline = moment - timedelta(hours=hours)
        messages: list[str] = []
        for order in self._orders.list_delivered_before(deadline):
            note = f"送达超过 {hours} 小时，系统自动确认完成"
            try:
                self._flow.transition(
                    order.order_id, OrderEvent.AUTO_COMPLETE, None, note=note
                )
            except WaimaiError as exc:
                messages.append(f"订单 {order.order_id} 自动完成失败：{exc}")
            else:
                messages.append(f"订单 {order.order_id} 送达超时，已自动确认完成")
        return messages

    # ---- Qt 定时器 ----

    def start(self, interval_ms: int = DEFAULT_INTERVAL_MS) -> None:
        """启动界面定时器（重复调用无副作用）。"""
        if self._timer is not None:
            return
        # PyQt5 是二进制扩展，astroid 看不到 QTimer 的导出，需显式豁免。
        from PyQt5.QtCore import QTimer  # pylint: disable=import-outside-toplevel,no-name-in-module

        timer = QTimer()
        timer.setInterval(interval_ms)
        timer.timeout.connect(self.scan)
        timer.start()
        self._timer = timer

    def stop(self) -> None:
        """停止界面定时器（应用退出时由容器调用）。"""
        timer = self._timer
        if timer is not None:
            timer.stop()
            self._timer = None
