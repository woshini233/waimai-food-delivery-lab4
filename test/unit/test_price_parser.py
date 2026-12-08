"""单元测试：金额文本解析 ``waimai.domain.rules.parse_yuan``（实验四·软件测试）。

被测子功能选择理由
------------------
``parse_yuan`` 是「用户输入 → 领域模型」的关键转换函数，被下单、改价、充值等入口共用：

* 纯函数、无 IO，天然适合单元测试（手册 2.2「单元测试 = 最小程序模块」）；
* 边界密集：空串、前后空格、货币前缀、小数位数、0/负数、上限 100000 元、
  非数字 / 指数形式（``1e3``）/ 特殊浮点值（``nan`` / ``inf``）/ 全角数字；
* 现有测试仅 5 条合法 + 5 条非法（``tests/test_entities.py:309-316``），
  未覆盖上述边界，是实验三遗留的缺陷高发点。

用例设计见 ``实验4/test/测试报告.md`` 表 2-1；编号 T01~T30 与本文件一一对应。
"""

from __future__ import annotations

import pytest

from waimai.domain.errors import ValidationError
from waimai.domain.rules import parse_yuan

# (用例编号, 输入文本, 期望分值)
VALID_CASES = [
    ("T01", "12.50", 1250),            # 两位小数（最常见路径）
    ("T02", "12.5", 1250),             # 一位小数
    ("T03", "7.5", 750),
    ("T04", "0.01", 1),                # 最小合法金额（1 分）
    ("T05", "￥25", 2500),             # 带人民币符号
    ("T06", " ￥ 25.5 ", 2550),        # 符号前后有空格（UI 粘贴常见）
    ("T07", "100000", 10_000_000),     # 上限边界（100000 元）
    ("T08", "100000.00", 10_000_000),  # 上限的两位小数写法
    ("T09", "99999.99", 9_999_999),
    ("T10", "0.005", 1),               # 半舍入到 1 分（真值 0.5 分，四舍五入进位）
    ("T11", "1.005", 101),             # 100.5 分 → 101（消除二进制浮点误差）
    ("T12", "12.345", 1235),           # 1234.5 分 → 1235（round-half-up，非银行家舍入）
]

INVALID_CASES = [
    ("T13", ""),              # 空串
    ("T14", "   "),           # 全空白
    ("T15", "abc"),           # 非数字
    ("T16", "12.3.4"),        # 多个小数点
    ("T17", "0"),             # 金额为 0
    ("T18", "0.004"),         # 不足 1 分（四舍五入后为 0 分）
    ("T19", "-1"),            # 负数
    ("T20", "+5"),            # 正号（金额文本规范不允许）
    ("T21", "1e3"),           # 科学计数法（曾被误接受为 1000 元）
    ("T22", "nan"),           # 特殊浮点值（曾抛未捕获 ValueError）
    ("T23", "NaN"),
    ("T24", "inf"),           # 无穷大
    ("T25", "-inf"),
    ("T26", "1,000"),         # 千分位分隔符
    ("T27", "100000.01"),     # 超过上限 1 分
    ("T28", "１２"),          # 全角数字（曾被误接受为 12 元）
    ("T29", "1 2"),           # 中间带空格
    ("T30", "12元"),          # 带单位（只允许 ￥ 前缀）
]


@pytest.mark.parametrize(("case_id", "text", "cents"), VALID_CASES)
def test_parse_yuan_accepts(case_id: str, text: str, cents: int) -> None:
    """合法金额：返回整数分，且与期望值完全一致。"""
    assert parse_yuan(text) == cents, f"{case_id}: {text!r} 解析结果不符"


@pytest.mark.parametrize(("case_id", "text"), INVALID_CASES)
def test_parse_yuan_rejects(case_id: str, text: str) -> None:
    """非法金额：必须抛领域异常 ``ValidationError``（而不是 ValueError 逃逸）。"""
    with pytest.raises(ValidationError):
        parse_yuan(text)


def test_parse_yuan_error_message_mentions_amount() -> None:
    """错误信息必须可被 UI 直接展示：包含「金额」二字。"""
    with pytest.raises(ValidationError, match="金额"):
        parse_yuan("abc")


def test_parse_yuan_returns_int_cents() -> None:
    """返回类型必须是 int（分），避免下游金额计算出现浮点误差。"""
    result = parse_yuan("12.50")
    assert isinstance(result, int) and not isinstance(result, bool)
