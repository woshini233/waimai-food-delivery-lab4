"""可注入时钟。

两个定时任务（15 分钟超时提醒、24 小时自动完成）如果在演示里真的等 15 分钟/24 小时，
验收就没法做了。所以全系统只通过 :class:`Clock` 取「现在」：

* 生产/演示运行用 :class:`SystemClock`（真实时间）；
* 自动化测试用 :class:`FakeClock`，测试里 ``advance(minutes=15)`` 一秒跨过阈值；
* UI 演示模式用 ``FakeClock`` + 定时器每秒推进若干分钟，屏幕上能看到倒计时快速走完。

因为所有时间判定（:func:`waimai.domain.rules.is_accept_timeout_expired` 等）都接收
显式的 ``now`` 参数，实体与规则层不需要知道 Clock 的存在。
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import datetime, timedelta


class Clock(ABC):
    """时间来源接口。"""

    @abstractmethod
    def now(self) -> datetime:
        """返回当前时刻（本地时区、naive datetime）。"""


class SystemClock(Clock):
    """真实系统时钟。"""

    def now(self) -> datetime:
        """返回 ``datetime.now()``。"""
        return datetime.now()


class FakeClock(Clock):
    """可手动推进的假时钟（测试与演示加速）。"""

    def __init__(self, start: datetime | None = None) -> None:
        self._now = start or datetime(2026, 1, 1, 10, 0, 0)

    def now(self) -> datetime:
        """返回当前被设定的时刻。"""
        return self._now

    def advance(
        self,
        *,
        seconds: int = 0,
        minutes: int = 0,
        hours: int = 0,
        days: int = 0,
    ) -> datetime:
        """向前推进指定时长，返回推进后的时刻。"""
        delta = timedelta(seconds=seconds, minutes=minutes, hours=hours, days=days)
        self._now += delta
        return self._now

    def set_to(self, moment: datetime) -> datetime:
        """直接跳到指定时刻（模拟跨天等场景）。"""
        if moment < self._now:
            raise ValueError("假时钟只允许向前拨动，避免测试出现时间倒流")
        self._now = moment
        return self._now
