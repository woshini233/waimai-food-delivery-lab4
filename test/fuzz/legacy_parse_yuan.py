"""未修复版本 ``parse_yuan`` 的冻结副本（模糊测试靶场之一）。

来源：``实验4`` 仓库 ``HEAD:project/waimai/domain/rules.py:186-199``（实验四缺陷
D-1/D-2/D-3 修复之前的实现，逐行照抄，只把模块内依赖改为从 ``waimai`` 导入）。

为什么需要这个副本：实验四的修复已经落到 ``waimai/domain/rules.py``，而模糊测试
实验要求「用模糊测试工具找出能导致崩溃的输入并复现」。把**修复前**的实现冻结在
本文件里，就可以在任意时刻复现 fuzzer 发现崩溃的过程，并且与修复后的实现形成
对照（同一 fuzzer、同一语料：旧版有崩溃，新版 0 崩溃）。

已知缺陷（均由本文件复现，详见 ``实验4/test/测试报告.md``）：
* D-1 ``float("nan")`` 不抛异常，``round(nan * 100)`` 抛未捕获的
  ``ValueError: cannot convert float NaN to integer``（崩溃）；
* D-2 ``"0.005"`` → ``round(0.5) == 0``，返回 0 分，绕过 ``value > 0`` 校验；
* D-3 ``"1.005"`` → 浮点误差得到 100 分（少 1 分），``"12.345"`` → 1234 分。
"""

from __future__ import annotations

from waimai.domain.errors import ValidationError


def parse_yuan(text: str) -> int:
    """用户输入的「元」文本 → 整数分；非法输入抛 :class:`ValidationError`。

    这是实验三交付时的原始实现（实验四已修复，见
    ``project/waimai/domain/rules.py`` 中同名函数）。
    """
    cleaned = text.strip().removeprefix("￥").strip()
    if not cleaned:
        raise ValidationError("金额不能为空")
    try:
        value = float(cleaned)
    except ValueError as exc:
        raise ValidationError(f"金额格式不正确：{text}") from exc
    if value <= 0:
        raise ValidationError("金额必须大于 0")
    if value > 100000:
        raise ValidationError("金额过大")
    return round(value * 100)
