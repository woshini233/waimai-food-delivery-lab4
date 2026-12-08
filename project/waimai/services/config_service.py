"""系统参数服务（M1/M7）：三个时间阈值的读取与修改（REQ-013/014/022/029）。"""

from __future__ import annotations

from datetime import datetime

from ..data.database import Database
from ..data.repositories import ConfigRepository, LogRepository
from ..domain.entities import OperationLog, Session, SystemConfig
from ..domain.enums import Permission
from ..domain.errors import ValidationError
from ..domain.rules import require_permission
from ..infra.clock import Clock
from ..infra.ids import new_log_id


class ConfigService:
    """读取与更新 ``system_config`` 中的三个时间参数。

    参数范围来自 :mod:`waimai.domain.config_spec`：待支付超时 5~60 分钟、
    超时未接单 5~60 分钟、送达后自动完成 2~72 小时。管理员修改后立即生效，
    调度器下一轮扫描（默认 60 秒）即使用新阈值。
    """

    def __init__(
        self,
        db: Database,
        configs: ConfigRepository,
        logs: LogRepository,
        clock: Clock,
    ) -> None:
        self._db = db
        self._configs = configs
        self._logs = logs
        self._clock = clock

    def all_configs(self, session: Session | None = None) -> list[SystemConfig]:
        """列出全部参数；非管理员仅可读。"""
        del session  # 所有登录角色均可查看参数说明，仅修改需要管理员权限
        return self._configs.all()

    def update(self, session: Session, key: str, value: int) -> SystemConfig:
        """修改一个参数并写操作日志（REQ-029）。"""
        require_permission(session, Permission.CONFIG_UPDATE)
        old = self._configs.get(key)
        if old is None:
            raise ValidationError(f"未知的系统参数：{key}")
        limit = SystemConfig.limits_for(key)
        if limit is None:
            raise ValidationError(f"参数 {key} 不支持范围校验")
        low, high = limit
        if not low <= int(value) <= high:
            raise ValidationError(f"{old.description or key} 必须在 {low}~{high} 之间")
        moment = self._clock.now()
        with self._db.transaction():
            self._configs.set(key, int(value), updated_by=session.user_id)
            self._logs.append(
                OperationLog(
                    log_id=new_log_id(moment),
                    actor_id=session.user_id,
                    actor_role=session.role,
                    action="config.update",
                    target_type="config",
                    target_id=key,
                    detail=f"{key}: {old.value} → {int(value)}",
                    created_at=moment,
                )
            )
        return self._configs.get(key) or SystemConfig(key=key, value=int(value))

    def pay_timeout_minutes(self) -> int:
        """待支付超时（分钟，REQ-014）。"""
        return self._configs.get_int(SystemConfig.KEY_PAY_TIMEOUT, 15)

    def accept_timeout_minutes(self) -> int:
        """超时未接单阈值（分钟，REQ-013）。"""
        return self._configs.get_int(SystemConfig.KEY_ACCEPT_TIMEOUT, 15)

    def auto_complete_hours(self) -> int:
        """送达后自动完成（小时，REQ-022）。"""
        return self._configs.get_int(SystemConfig.KEY_AUTO_COMPLETE, 24)

    def describe(self, key: str) -> str:
        """参数说明文案（含范围），供管理端参数页展示。"""
        config = self._configs.get(key)
        limit = SystemConfig.limits_for(key)
        if config is None:
            return ""
        suffix = f"（{limit[0]}~{limit[1]}）" if limit else ""
        return f"{config.description}{suffix}"

    def now(self) -> datetime:
        """当前业务时间（便于测试注入 FakeClock）。"""
        return self._clock.now()
