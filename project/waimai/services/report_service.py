"""统计报表服务（M7）：商家营业看板、平台治理看板与操作日志检索（REQ-025~028）。

约定（UI 按此字典键直接渲染，契约见 ``docs/服务接口契约.md`` 第 8 节）：

* :meth:`ReportService.shop_dashboard` 返回 ``shop_id / shop_name /
  today_orders / today_revenue_cents / avg_order_cents / status_counts /
  trend / top_dishes``。
* :meth:`ReportService.platform_dashboard` 返回 ``orders / users / shops /
  gmv_cents / status_counts``。
* 时间维度统一按数据库的 UTC 日期（``substr(created_at, 1, 10)``）聚合，
  趋势固定返回最近 7 天、状态分布固定返回 11 个状态键（无数据填 0），
  这样界面不需要自己补零。
"""

from __future__ import annotations

from datetime import datetime, time, timedelta, timezone

from ..data import mappers
from ..data.database import Database
from ..data.repositories import (
    LogRepository,
    OrderRepository,
    ShopRepository,
    UserRepository,
)
from ..domain.entities import OperationLog, Session
from ..domain.enums import OrderStatus, Permission, Role
from ..domain.errors import NotFoundError, PermissionDeniedError, ValidationError
from ..domain.rules import has_permission, require_permission

#: 商家看板趋势展示天数。
TREND_DAYS = 7

#: 日志查询单次上限（防止管理端一次拉爆界面）。
LOG_LIMIT_MAX = 500


class ReportService:
    """统计、看板与审计日志查询（M7）。"""

    def __init__(  # pylint: disable=too-many-arguments
        self,
        db: Database,
        orders: OrderRepository,
        users: UserRepository,
        shops: ShopRepository,
        logs: LogRepository,
    ) -> None:
        self._db = db
        self._orders = orders
        self._users = users
        self._shops = shops
        self._logs = logs

    # ---- 商家看板 ----

    def shop_dashboard(self, session: Session) -> dict[str, object]:
        """商家营业看板：今日单量/营业额/客单价、11 状态分布、7 日趋势、热销 Top5。"""
        require_permission(session, Permission.STAT_VIEW_SHOP)
        if not session.shop_id:
            raise ValidationError("当前账号未绑定店铺")
        shop = self._shops.by_id(session.shop_id)
        if shop is None:
            raise NotFoundError(f"店铺不存在：{session.shop_id}")
        days = self._recent_days()
        rows = self._orders.daily_summary(session.shop_id, self._trend_since())
        by_day = {str(row["day"]): row for row in rows}
        trend = [self._trend_point(day, by_day) for day in days]
        today_orders = int(trend[-1]["orders"])
        revenue = int(trend[-1]["revenue_cents"])
        return {
            "shop_id": shop.shop_id,
            "shop_name": shop.name,
            "today_orders": today_orders,
            "today_revenue_cents": revenue,
            "avg_order_cents": revenue // today_orders if today_orders else 0,
            "status_counts": self._fill_status_counts(
                self._orders.count_by_status(session.shop_id)
            ),
            "trend": trend,
            "top_dishes": self._top_dishes(session.shop_id),
        }

    # ---- 平台看板 ----

    def platform_dashboard(self, session: Session) -> dict[str, object]:
        """平台治理看板：全平台订单/用户/店铺总量、已完成订单 GMV 与状态分布。"""
        require_permission(session, Permission.ORDER_VIEW_ALL)
        orders = int(self._db.scalar("SELECT COUNT(*) FROM orders", default=0) or 0)
        users = int(self._db.scalar("SELECT COUNT(*) FROM users", default=0) or 0)
        shops = int(self._db.scalar("SELECT COUNT(*) FROM shops", default=0) or 0)
        gmv = int(
            self._db.scalar(
                "SELECT COALESCE(SUM(payable_cents), 0) FROM orders WHERE status = ?",
                (OrderStatus.COMPLETED.value,),
                default=0,
            )
            or 0
        )
        rows = self._db.query_all(
            "SELECT status, COUNT(*) AS amount FROM orders GROUP BY status"
        )
        raw = {str(row["status"]): int(row["amount"]) for row in rows}
        return {
            "orders": orders,
            "users": users,
            "shops": shops,
            "gmv_cents": gmv,
            "status_counts": self._fill_status_counts(raw),
        }

    # ---- 操作日志 ----

    def operation_logs(
        self,
        session: Session,
        actor_id: str = "",
        action: str = "",
        target_type: str = "",
        limit: int = 200,
    ) -> list[OperationLog]:
        """检索操作日志：管理员全量、商家本店、其他角色无权限（REQ-027/028）。"""
        capped = max(1, min(int(limit), LOG_LIMIT_MAX))
        if has_permission(session.role, Permission.LOG_VIEW_GLOBAL):
            return self._logs.search(actor_id, action, target_type, capped)
        if has_permission(session.role, Permission.LOG_VIEW_OWN_SHOP):
            return self._shop_logs(session, actor_id, action, target_type, capped)
        raise PermissionDeniedError("当前角色无权查看操作日志")

    # ---- 内部辅助 ----

    def _shop_logs(
        self,
        session: Session,
        actor_id: str,
        action: str,
        target_type: str,
        limit: int,
    ) -> list[OperationLog]:
        """商家日志查询：按 ``operation_logs.shop_id`` 限定在本店范围。"""
        shop_pk = mappers.to_pk(session.shop_id)
        if shop_pk is None:
            return []
        sql = (
            "SELECT l.*, o.order_no AS order_no FROM operation_logs l "
            "LEFT JOIN orders o ON o.id = l.order_id WHERE l.shop_id = ?"
        )
        params: list[object] = [shop_pk]
        if actor_id:
            sql += " AND l.actor_id = ?"
            params.append(mappers.to_pk(actor_id))
        if action:
            sql += " AND l.action LIKE ?"
            params.append(f"%{action}%")
        if target_type:
            sql += " AND l.target_type = ?"
            params.append(target_type)
        sql += " ORDER BY l.created_at DESC LIMIT ?"
        params.append(limit)
        return [mappers.log_from_row(row) for row in self._db.query_all(sql, params)]

    @staticmethod
    def _fill_status_counts(raw: dict[str, int]) -> dict[str, int]:
        """按 11 个订单状态补零，保证界面表格列固定。"""
        result = {status.value: 0 for status in OrderStatus}
        for key, value in raw.items():
            if key in result:
                result[key] = int(value)
        return result

    @staticmethod
    def _recent_days() -> list[str]:
        """最近 7 天的 UTC 日期串（升序，最后一个是今天）。"""
        now = datetime.now(timezone.utc)
        return [
            (now - timedelta(days=offset)).strftime("%Y-%m-%d")
            for offset in range(TREND_DAYS - 1, -1, -1)
        ]

    @staticmethod
    def _trend_since() -> datetime:
        """趋势查询起点：本地时间 7 天前的 00:00（映射层会转成 UTC 文本）。"""
        start = (datetime.now() - timedelta(days=TREND_DAYS - 1)).date()
        return datetime.combine(start, time.min)

    @staticmethod
    def _trend_point(day: str, by_day: dict[str, object]) -> dict[str, object]:
        """构造趋势中的一天；无订单时补 0。"""
        row = by_day.get(day)
        if row is None:
            return {"date": day, "orders": 0, "revenue_cents": 0}
        return {
            "date": day,
            "orders": int(row["orders"]),  # type: ignore[index]
            "revenue_cents": int(row["revenue_cents"] or 0),  # type: ignore[index]
        }

    def _top_dishes(self, shop_id: str) -> list[dict[str, object]]:
        """本店已完成订单的热销 Top5（按销量、销售额排序）。"""
        rows = self._db.query_all(
            "SELECT oi.dish_name_snapshot AS name, SUM(oi.quantity) AS quantity, "
            "SUM(oi.subtotal_cents) AS revenue_cents FROM order_items oi "
            "JOIN orders o ON o.id = oi.order_id "
            "WHERE o.shop_id = ? AND o.status = ? "
            "GROUP BY oi.dish_name_snapshot ORDER BY quantity DESC LIMIT 5",
            (mappers.to_pk(shop_id), OrderStatus.COMPLETED.value),
        )
        return [
            {
                "name": str(row["name"]),
                "quantity": int(row["quantity"]),
                "revenue_cents": int(row["revenue_cents"]),
            }
            for row in rows
        ]

    @staticmethod
    def _role_label(session: Session) -> str:
        """会话角色中文名（日志检索提示用）。"""
        return session.role.value if isinstance(session.role, Role) else ""
