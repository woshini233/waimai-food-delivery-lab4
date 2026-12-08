"""应用配置：数据库位置、演示数据、日志级别。

配置来源优先级：环境变量 > 默认值。桌面单机应用不引入配置文件，避免「配置找不到」
成为演示事故；需要切换数据库时用 ``WAIMAI_DB_PATH`` 环境变量即可（测试也这么用）。
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

#: 环境变量名
ENV_DB_PATH = "WAIMAI_DB_PATH"
ENV_SEED = "WAIMAI_SEED"
ENV_LOG_LEVEL = "WAIMAI_LOG_LEVEL"


@dataclass(frozen=True)
class AppConfig:
    """运行期配置（不可变，由 :meth:`from_env` 构造）。"""

    db_path: Path
    seed_demo: bool = True
    log_level: str = "INFO"

    @classmethod
    def default(cls) -> AppConfig:
        """默认配置：数据库放 ``./runtime/waimai.db``，首次启动写入演示数据。"""
        return cls(db_path=Path.cwd() / "runtime" / "waimai.db")

    @classmethod
    def from_env(cls) -> AppConfig:
        """从环境变量读取配置；``WAIMAI_SEED=0`` 可关闭演示数据写入。"""
        raw_path = os.environ.get(ENV_DB_PATH, "").strip()
        db_path = Path(raw_path) if raw_path else cls.default().db_path
        seed = os.environ.get(ENV_SEED, "1").strip() not in {"0", "false", "False"}
        level = os.environ.get(ENV_LOG_LEVEL, "INFO").strip().upper() or "INFO"
        return cls(db_path=db_path, seed_demo=seed, log_level=level)

    def with_db_path(self, path: Path) -> AppConfig:
        """返回替换了数据库路径的新配置（测试里用于指向临时文件）。"""
        return AppConfig(db_path=path, seed_demo=self.seed_demo, log_level=self.log_level)
