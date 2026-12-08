"""SQLite 连接与事务管理。

设计要点（对应实验二组件图的基础设施层，替代 MySQL/Redis 的单机降级）：

* **单文件库 + WAL**：桌面应用单进程，WAL 让读写互不阻塞，避免 UI 线程读时被写锁卡住。
* **写事务一律 ``BEGIN IMMEDIATE``**：下单等「扣库存 + 建单 + 日志」在事务开始就取写锁，
  避免「先读后写」升级锁导致的 ``database is locked``；配合 ``busy_timeout`` 等待。
* **嵌套调用用 SAVEPOINT**：服务层方法可以互相调用（下单内部调审计与退款），
  内层进入时不重新 BEGIN，而是 ``SAVEPOINT``，异常只回滚内层。
* **外键必须每条连接打开**：SQLite 默认不校验外键，``PRAGMA foreign_keys = ON`` 是连接级设置。
* **线程模型**：一个 :class:`Database` 持有一个连接 + 可重入锁；桌面端所有数据库访问都在
  主线程（定时扫描也由 QTimer 主线程触发），锁只是防御性保护。
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from waimai.domain.errors import WaimaiError

#: 建库脚本与本模块同目录，随包分发（见 pyproject 的 package-data）。
SCHEMA_FILE = Path(__file__).with_name("schema.sql")


class DatabaseError(WaimaiError):
    """数据库层错误：建库失败、事务嵌套异常、连接已关闭等。"""


class Database:
    """一个 SQLite 数据库的拥有者：负责建库、连接参数、事务与简单查询封装。"""

    def __init__(self, path: str | Path, schema_file: Path | None = None) -> None:
        self._path = str(path)
        self._schema_file = schema_file or SCHEMA_FILE
        self._lock = threading.RLock()
        self._conn: sqlite3.Connection | None = None
        self._depth = 0

    # ---- 构建 ----

    @classmethod
    def in_memory(cls) -> Database:
        """测试用内存库（``:memory:``，进程退出即消失）。"""
        return cls(":memory:")

    @property
    def path(self) -> str:
        """数据库文件路径（内存库为 ``:memory:``）。"""
        return self._path

    # ---- 连接与建库 ----

    def connect(self) -> sqlite3.Connection:
        """惰性建立连接并设置 PRAGMA；重复调用返回同一连接。"""
        with self._lock:
            if self._conn is not None:
                return self._conn
            if self._path != ":memory:":
                Path(self._path).parent.mkdir(parents=True, exist_ok=True)
            conn = sqlite3.connect(self._path, isolation_level=None, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute("PRAGMA journal_mode = WAL")
            conn.execute("PRAGMA synchronous = NORMAL")
            conn.execute("PRAGMA busy_timeout = 5000")
            self._conn = conn
            return conn

    def initialize(self) -> None:
        """执行 schema.sql 建表（幂等：脚本内全部 ``CREATE TABLE IF NOT EXISTS``）。"""
        sql = self._schema_file.read_text(encoding="utf-8")
        with self._lock:
            self.connect().executescript(sql)

    def close(self) -> None:
        """关闭连接（应用退出时调用）。"""
        with self._lock:
            if self._conn is not None:
                self._conn.close()
                self._conn = None
                self._depth = 0

    def __enter__(self) -> Database:
        self.connect()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.close()

    # ---- 事务 ----

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """写事务上下文：最外层 ``BEGIN IMMEDIATE``，内层 ``SAVEPOINT``，异常自动回滚。"""
        with self._lock:
            conn = self.connect()
            outermost = self._depth == 0
            savepoint = f"sp_{self._depth}"
            if outermost:
                conn.execute("BEGIN IMMEDIATE")
            else:
                conn.execute(f"SAVEPOINT {savepoint}")
            self._depth += 1
            try:
                yield conn
            except BaseException:
                self._depth -= 1
                if outermost:
                    conn.execute("ROLLBACK")
                else:
                    conn.execute(f"ROLLBACK TO {savepoint}")
                    conn.execute(f"RELEASE {savepoint}")
                raise
            self._depth -= 1
            if outermost:
                conn.execute("COMMIT")
            else:
                conn.execute(f"RELEASE {savepoint}")

    # ---- 查询封装 ----

    def query_all(self, sql: str, params: Sequence[Any] = ()) -> list[sqlite3.Row]:
        """执行查询并返回全部行（自动提交读事务，不需要外层 transaction）。"""
        with self._lock:
            return list(self.connect().execute(sql, params).fetchall())

    def query_one(self, sql: str, params: Sequence[Any] = ()) -> sqlite3.Row | None:
        """执行查询并返回第一行，未命中返回 ``None``。"""
        with self._lock:
            return self.connect().execute(sql, params).fetchone()

    def scalar(self, sql: str, params: Sequence[Any] = (), default: Any = None) -> Any:
        """返回第一行第一列，未命中返回 ``default``。"""
        row = self.query_one(sql, params)
        return default if row is None else row[0]

    def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        """执行单条写语句并返回受影响行数；**必须在 transaction 内调用**。"""
        with self._lock:
            if self._depth == 0:
                raise DatabaseError("写操作必须在 transaction() 事务内执行")
            return self.connect().execute(sql, params).rowcount

    def insert(self, sql: str, params: Sequence[Any] = ()) -> int:
        """执行 INSERT 并返回自增主键；**必须在 transaction 内调用**。"""
        with self._lock:
            if self._depth == 0:
                raise DatabaseError("写操作必须在 transaction() 事务内执行")
            cursor = self.connect().execute(sql, params)
            return int(cursor.lastrowid)
