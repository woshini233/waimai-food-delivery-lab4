"""基础设施层：配置、时钟、密码、编号、审计、定时扫描、模拟支付网关。

本层不包含业务规则，只提供「技术实现」：把可替换的外部依赖（时间、随机数、支付网关）
收敛到几个小对象里，便于测试注入与演示加速。
"""

from waimai.infra.clock import Clock, FakeClock, SystemClock
from waimai.infra.config import AppConfig
from waimai.infra.payment import SimulatedPayGateway
from waimai.infra.security import hash_password, verify_password

__all__ = [
    "AppConfig",
    "Clock",
    "FakeClock",
    "SimulatedPayGateway",
    "SystemClock",
    "hash_password",
    "verify_password",
]
