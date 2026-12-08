"""领域枚举：角色、订单状态、状态机事件、退款类型、纠纷责任方与权限码。

本模块只依赖标准库，禁止导入 Qt / 数据库相关模块，保证领域层可独立测试。
枚举取值与实验二 UML 类图、状态图保持一一对应（中文取值同时作为 UI 展示文案）。
"""

from __future__ import annotations

from enum import Enum


class Role(str, Enum):
    """四类用户角色（UML 类图 P1 包 User 的四个子类）。"""

    CUSTOMER = "顾客"
    MERCHANT = "商家"
    COURIER = "配送员"
    ADMIN = "平台管理员"


class OrderStatus(str, Enum):
    """订单 11 种状态（UML 类图 ``OrderStatus`` 枚举，状态图 S1~S11）。"""

    PENDING_PAYMENT = "待支付"                # S1
    PAID_WAITING_ACCEPT = "已支付待接单"      # S2
    ACCEPTED_COOKING = "已接单制作中"          # S3
    READY_TO_DISPATCH = "待配送"              # S4
    DISPATCHING = "配送中"                    # S5
    DELIVERED = "已送达"                      # S6
    COMPLETED = "已完成"                      # S7
    CANCELLED = "已取消"                      # S8
    REFUNDING = "退款中"                      # S9
    REFUNDED = "已退款"                       # S10
    DELIVERY_FAILED = "配送失败"              # S11

    @property
    def is_final(self) -> bool:
        """是否为终态（已完成 / 已取消 / 已退款 / 配送失败）。"""
        return self in FINAL_STATUSES

    @property
    def is_refundable(self) -> bool:
        """是否处于「可申请退款并转退款中」的状态（S3/S4/S5，见状态图）。"""
        return self in (OrderStatus.ACCEPTED_COOKING,
                        OrderStatus.READY_TO_DISPATCH,
                        OrderStatus.DISPATCHING)


#: 订单终态集合（状态图 legend：终态 = 已完成 / 已退款 / 配送失败）。
#: 已取消在业务上同样是终态，一并列入，见 REQ-014 的 11 状态说明。
FINAL_STATUSES: frozenset[OrderStatus] = frozenset(
    {
        OrderStatus.COMPLETED,
        OrderStatus.CANCELLED,
        OrderStatus.REFUNDED,
        OrderStatus.DELIVERY_FAILED,
    }
)

#: 尚未终结、仍可流转的状态（用于定时扫描与 UI 过滤）。
ACTIVE_STATUSES: frozenset[OrderStatus] = frozenset(
    status for status in OrderStatus if status not in FINAL_STATUSES
)


class OrderEvent(str, Enum):
    """订单状态机事件（状态图 16 条合法转换上的 17 个事件标签）。

    同一状态对可能对应多个事件（如 S1→S8 有「超时未付」与「顾客主动取消」），
    事件名是审计日志里的操作类型，状态对才是「合法转换」的计数口径。
    """

    PAY = "支付成功"
    TIMEOUT_UNPAID = "超时未支付"
    CANCEL_BY_CUSTOMER = "顾客主动取消"
    CANCEL_BEFORE_ACCEPT = "接单前取消"
    REJECT = "商家拒单"
    ACCEPT = "商家接单"
    PRICE_CHANGE_CONFIRMED = "改价确认"
    MARK_MANUFACTURED = "标记制作完成"
    REFUND_APPROVED = "退款申请经同意"
    START_DELIVERY = "配送员取餐出发"
    TIMEOUT_NO_COURIER = "超时无骑手提醒"
    DELIVERED = "配送员点击送达"
    DELIVERY_FAILED = "上报配送失败"
    CONFIRM_RECEIPT = "顾客确认收货"
    AUTO_COMPLETE = "送达超时自动完成"
    REFUND_ARRIVED = "退款到账"


class RefundType(str, Enum):
    """退款类型，决定库存是否回补（REQ-018 的唯一分界）。"""

    CANCEL_REFUND = "取消退款"      # 未标记制作完成：全额退款 + 回补库存
    AFTERSALE_REFUND = "售后退款"   # 已标记制作完成：全额退款 + 不回补库存
    DISPUTE_REFUND = "纠纷退款"     # 平台裁决产生的退款

    @property
    def restock(self) -> bool:
        """该类型退款是否回补库存：只有「取消退款」回补。"""
        return self is RefundType.CANCEL_REFUND


class DisputeLiableParty(str, Enum):
    """纠纷责任方（REQ-020）。"""

    CUSTOMER = "顾客"
    MERCHANT = "商家"
    COURIER = "配送员"
    PLATFORM = "平台"


class ReviewLevel(int, Enum):
    """评价等级（REQ-023：1~5 星）。"""

    ONE = 1
    TWO = 2
    THREE = 3
    FOUR = 4
    FIVE = 5


class PaymentMethod(str, Enum):
    """支付方式（模拟支付网关，无真实资金流转）。"""

    ALIPAY = "支付宝"
    WECHAT = "微信支付"
    BALANCE = "余额支付"


class Permission(str, Enum):
    """RBAC 权限码（REQ-030 页面 + 接口双层校验）。"""

    ORDER_CREATE = "order.create"
    ORDER_CANCEL = "order.cancel"
    ORDER_CONFIRM = "order.confirm"
    ORDER_ACCEPT = "order.accept"
    ORDER_REJECT = "order.reject"
    ORDER_MANUFACTURE = "order.manufacture"
    PRICE_CHANGE_REQUEST = "price.change.request"
    PRICE_CHANGE_CONFIRM = "price.change.confirm"
    REFUND_REQUEST = "refund.request"
    REFUND_APPROVE = "refund.approve"
    DELIVERY_GRAB = "delivery.grab"
    DELIVERY_PICKUP = "delivery.pickup"
    DELIVERY_DELIVER = "delivery.deliver"
    DELIVERY_FAIL = "delivery.fail"
    DISH_MANAGE = "dish.manage"
    STOCK_REPLENISH = "stock.replenish"
    SHOP_MANAGE = "shop.manage"
    DISPUTE_JUDGE = "dispute.judge"
    ACCOUNT_MANAGE = "account.manage"
    CONFIG_UPDATE = "config.update"
    LOG_VIEW_GLOBAL = "log.view.global"
    LOG_VIEW_OWN_SHOP = "log.view.own_shop"
    ORDER_VIEW_OWN = "order.view.own"
    ORDER_VIEW_SHOP = "order.view.shop"
    ORDER_VIEW_ALL = "order.view.all"
    STAT_VIEW_SHOP = "stat.view.shop"
    REVIEW_CREATE = "review.create"
