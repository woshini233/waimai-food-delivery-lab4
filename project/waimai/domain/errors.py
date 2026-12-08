"""领域异常：业务错误统一继承 :class:`WaimaiError`，便于 UI 层一次性捕获并弹窗。"""

from __future__ import annotations


class WaimaiError(Exception):
    """所有业务异常的根类型。``message`` 直接作为 UI 提示文案。"""

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class ValidationError(WaimaiError):
    """字段校验失败（如金额为负、评分为 0、手机号格式非法）。"""


class NotFoundError(WaimaiError):
    """实体不存在（订单号/用户 ID/菜品 ID 未命中）。"""


class AuthError(WaimaiError):
    """登录失败：账号不存在、密码错误、账号被禁用。"""


class PermissionDeniedError(WaimaiError):
    """越权操作：当前角色没有该权限码，或数据范围越界。"""


class InvalidTransitionError(WaimaiError):
    """非法状态转换（状态图中不存在的 src→event→dst）。"""

    def __init__(self, order_id: str, source: object, event: object) -> None:
        super().__init__(
            f"订单 {order_id} 当前状态「{getattr(source, 'value', source)}」"
            f"不允许执行事件「{getattr(event, 'value', event)}」"
        )
        self.order_id = order_id
        self.source = source
        self.event = event


class InsufficientStockError(WaimaiError):
    """库存不足（含售罄）：整单回滚，不产生订单。"""

    def __init__(self, dish_name: str, need: int, left: int) -> None:
        super().__init__(f"「{dish_name}」库存不足：需要 {need} 份，仅剩 {left} 份")
        self.dish_name = dish_name
        self.need = need
        self.left = left


class DuplicateRequestError(WaimaiError):
    """幂等命中：同一 request_no 已经下过单，返回既有订单。"""

    def __init__(self, order_id: str) -> None:
        super().__init__(f"请求已处理，返回已存在订单 {order_id}")
        self.order_id = order_id


class ConfigRangeError(WaimaiError):
    """系统参数越界（超时未接单 5~60 分钟、自动完成 2~72 小时）。"""


class BusinessRuleError(WaimaiError):
    """其他业务规则冲突：如未标记制作完成却要求退款、非本人订单、店铺打烊等。"""


class PaymentError(WaimaiError):
    """模拟支付网关失败。"""
