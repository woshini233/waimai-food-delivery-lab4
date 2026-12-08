"""系统参数的键、默认值与合法范围（零依赖模块，供实体层与规则层共用）。

单独成模块是为了打破 ``entities <-> rules`` 的循环导入：
``config_spec`` 不导入任何 ``waimai`` 模块，实体与规则都可以安全地引用它。
"""

from __future__ import annotations

#: 待支付超时阈值（分钟）：REQ-014 待支付超时取消，默认 15，可配 5~60
PAY_TIMEOUT_KEY = "order.pay_timeout_minutes"
PAY_TIMEOUT_RANGE: tuple[int, int] = (5, 60)

#: 超时未接单阈值（分钟）：REQ-013 规定可配 5~60、步长 1
ACCEPT_TIMEOUT_KEY = "order.accept_timeout_minutes"
ACCEPT_TIMEOUT_RANGE: tuple[int, int] = (5, 60)

#: 送达后自动完成时限（小时）：REQ-022 规定可配 2~72
AUTO_COMPLETE_KEY = "order.auto_complete_hours"
AUTO_COMPLETE_RANGE: tuple[int, int] = (2, 72)

#: 全部系统参数的合法范围
CONFIG_RANGES: dict[str, tuple[int, int]] = {
    PAY_TIMEOUT_KEY: PAY_TIMEOUT_RANGE,
    ACCEPT_TIMEOUT_KEY: ACCEPT_TIMEOUT_RANGE,
    AUTO_COMPLETE_KEY: AUTO_COMPLETE_RANGE,
}

#: 首次建库写入的默认值（实验一需求给定的默认：15 分钟 / 15 分钟 / 24 小时）
DEFAULT_CONFIG_VALUES: dict[str, int] = {
    PAY_TIMEOUT_KEY: 15,
    ACCEPT_TIMEOUT_KEY: 15,
    AUTO_COMPLETE_KEY: 24,
}

#: 参数的中文说明，管理端「系统参数」页直接展示
CONFIG_DESCRIPTIONS: dict[str, str] = {
    PAY_TIMEOUT_KEY: "待支付超时阈值（分钟，5~60）：下单后超过该时长未支付则自动取消订单",
    ACCEPT_TIMEOUT_KEY: "超时未接单提醒阈值（分钟，5~60）：待配送超过该时长无骑手接单时提醒商家改派/加价",
    AUTO_COMPLETE_KEY: "送达后自动完成时限（小时，2~72）：超时未确认收货则自动完成订单",
}


def limits_for(key: str) -> tuple[int, int] | None:
    """返回配置键的合法范围；未知键返回 ``None``。"""
    return CONFIG_RANGES.get(key)
