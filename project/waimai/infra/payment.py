"""模拟支付网关（IPay 实现）。

真实支付需要商户资质与第三方 SDK，课程实验不具备条件，因此实现为**纯内存模拟网关**：

* :meth:`SimulatedPayGateway.charge` 按订单应付金额返回成功与流水号；
* :meth:`SimulatedPayGateway.refund` 按传入金额返回退款成功与流水号；
* :meth:`SimulatedPayGateway.fail_next` 供测试注入失败，验证「支付失败订单不出库/库存回滚」；
* 网关不写数据库，支付结果由服务层在订单事务里落库（``paid_at`` / ``refund_records``）。

这一点会在实验报告「与实验二设计的偏差」中明确说明：组件图里的「支付网关」为模拟实现。
"""

from __future__ import annotations

from waimai.domain.entities import Order
from waimai.domain.enums import PaymentMethod
from waimai.domain.errors import PaymentError
from waimai.infra import ids
from waimai.ports import IPay, PaymentResult


class SimulatedPayGateway(IPay):
    """确定性成功的模拟网关，可注入一次失败。"""

    def __init__(self) -> None:
        self._fail_next = False

    def fail_next(self) -> None:
        """让下一次支付/退款失败（测试用）。"""
        self._fail_next = True

    def _consume(self, prefix: str, amount_cents: int) -> PaymentResult:
        """统一的成功/失败判定与流水号生成。"""
        transaction_no = ids.new_payment_no()
        if self._fail_next:
            self._fail_next = False
            return PaymentResult(
                ok=False,
                transaction_no=transaction_no,
                amount_cents=amount_cents,
                message="模拟网关返回失败（测试注入）",
            )
        return PaymentResult(
            ok=True,
            transaction_no=transaction_no,
            amount_cents=amount_cents,
            message=f"{prefix}成功",
        )

    def charge(self, order: Order, method: PaymentMethod) -> PaymentResult:
        """收取订单应付金额；金额为 0 的订单视为支付成功但不产生流水。"""
        amount = order.compute_payable()
        if amount <= 0:
            raise PaymentError("订单应付金额必须大于 0")
        result = self._consume("支付", amount)
        if not result.ok:
            raise PaymentError(result.message)
        return result

    def refund(self, order: Order, amount_cents: int, reason: str) -> PaymentResult:
        """原路退款；金额不得超过订单实付。"""
        if amount_cents < 0:
            raise PaymentError("退款金额不能为负")
        if amount_cents > order.payable_cents:
            raise PaymentError(
                f"退款金额 {amount_cents} 超过订单实付 {order.payable_cents}（{reason}）"
            )
        result = self._consume("退款", amount_cents)
        if not result.ok:
            raise PaymentError(result.message)
        return result

    def describe(self) -> str:
        """网关自述文本，用于「系统参数/关于」页展示。"""
        return "模拟支付网关 v1（无真实资金流转，仅记录流水号）"
