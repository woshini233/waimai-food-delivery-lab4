"""业务编号生成：订单号、幂等请求号、退款单号、配送单号、日志号、支付流水号。

格式 ``前缀 + 时间戳(14 位) + 随机 6 位十六进制``，例如 ``OD20260101103000A1B2C3``：

* 时间戳前缀让订单号可读、可按时间排序、排查问题时一眼看出下单时刻；
* 随机后缀保证并发下单不撞号（同一秒内 16^6 ≈ 1677 万种组合）；
* 幂等键 ``request_no`` 用同样格式，但由「顾客端生成一次、整单复用」，重复提交复用同一个号，
  触发数据库唯一索引即命中幂等（REQ-021）。
"""

from __future__ import annotations

import secrets
from datetime import datetime

#: 各类编号前缀
ORDER = "OD"
REQUEST = "REQ"
REFUND = "RF"
DELIVERY = "DL"
LOG = "LG"
USER = "U"
DISH = "D"
SHOP = "S"
PAYMENT = "PAY"
REVIEW = "RV"
DISPUTE = "DP"
PRICE_CHANGE = "PC"


def new_id(prefix: str, moment: datetime | None = None) -> str:
    """生成 ``前缀 + yyyymmddHHMMSS + 6 位随机十六进制`` 的编号。"""
    stamp = (moment or datetime.now()).strftime("%Y%m%d%H%M%S")
    return f"{prefix}{stamp}{secrets.token_hex(3).upper()}"


def new_order_id(moment: datetime | None = None) -> str:
    """生成订单号。"""
    return new_id(ORDER, moment)


def new_request_no(moment: datetime | None = None) -> str:
    """生成幂等请求号（顾客端一次下单生成一次）。"""
    return new_id(REQUEST, moment)


def new_dish_id(moment: datetime | None = None) -> str:
    """生成菜品编号。"""
    return new_id(DISH, moment)


def new_shop_id(moment: datetime | None = None) -> str:
    """生成店铺编号。"""
    return new_id(SHOP, moment)


def new_user_id(moment: datetime | None = None) -> str:
    """生成用户编号。"""
    return new_id(USER, moment)


def new_refund_id(moment: datetime | None = None) -> str:
    """生成退款单号。"""
    return new_id(REFUND, moment)


def new_delivery_id(moment: datetime | None = None) -> str:
    """生成配送单号。"""
    return new_id(DELIVERY, moment)


def new_log_id(moment: datetime | None = None) -> str:
    """生成操作日志号。"""
    return new_id(LOG, moment)


def new_payment_no(moment: datetime | None = None) -> str:
    """生成模拟支付流水号。"""
    return new_id(PAYMENT, moment)
