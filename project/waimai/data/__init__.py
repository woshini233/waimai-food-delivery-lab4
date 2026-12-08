"""数据层：SQLite 连接、SQL 脚本、行 ↔ 实体映射、各表仓储。

服务层通过本包取得仓储实例，不直接持有 :class:`sqlite3.Connection`。
"""

from waimai.data.database import Database, DatabaseError
from waimai.data.repositories import (
    CartRepository,
    ConfigRepository,
    DeliveryRepository,
    DishRepository,
    DisputeRepository,
    IdempotencyRepository,
    LogRepository,
    OrderRepository,
    PriceChangeRepository,
    RefundRepository,
    ReviewRepository,
    ShopRepository,
    StockRepository,
    UserRepository,
)

__all__ = [
    "CartRepository",
    "ConfigRepository",
    "Database",
    "DatabaseError",
    "DeliveryRepository",
    "DishRepository",
    "DisputeRepository",
    "IdempotencyRepository",
    "LogRepository",
    "OrderRepository",
    "PriceChangeRepository",
    "RefundRepository",
    "ReviewRepository",
    "ShopRepository",
    "StockRepository",
    "UserRepository",
]
