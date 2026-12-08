"""函数级覆盖率证据：``parse_yuan`` 的语句 / 分支覆盖率。

用法（在 ``实验4/project`` 下，先跑过带 ``--cov`` 的单元测试，生成 ``.coverage``）::

    python ../test/evidence/coverage_parse_yuan.py

输出写入同目录 ``unit_coverage_parse_yuan.txt``。
"""

from __future__ import annotations

import inspect
import pathlib
import sys

import coverage

PROJECT = pathlib.Path(__file__).resolve().parents[2] / "project"
sys.path.insert(0, str(PROJECT))

from waimai.domain.rules import parse_yuan  # noqa: E402  (需先把 project 加进 sys.path)

OUT = pathlib.Path(__file__).with_name("unit_coverage_parse_yuan.txt")

lines, start = inspect.getsourcelines(parse_yuan)
end = start + len(lines) - 1

cov = coverage.Coverage(data_file=str(PROJECT / ".coverage"))
cov.load()
data = cov.get_data()
filename = next(
    f for f in data.measured_files() if f.replace("\\", "/").endswith("domain/rules.py")
)
analysis = cov._analyze(filename)  # noqa: SLF001 - 只为取函数级统计

statements = {n for n in analysis.statements if start <= n <= end}
missing = {n for n in analysis.missing if start <= n <= end}
executed = len(statements) - len(missing)

branch_total = branch_taken = 0
for lineno, (total, taken) in analysis.branch_stats().items():
    if start <= lineno <= end:
        branch_total += total
        branch_taken += taken

report = "\n".join(
    [
        "被测函数: waimai.domain.rules.parse_yuan",
        f"源码区间: waimai/domain/rules.py:{start}-{end}",
        f"语句覆盖: {executed}/{len(statements)} = {100.0 * executed / len(statements):.1f}%",
        f"分支覆盖: {branch_taken}/{branch_total} = "
        f"{100.0 * branch_taken / branch_total if branch_total else 100.0:.1f}%",
        f"缺失行: {sorted(missing) if missing else '无'}",
        "",
    ]
)
OUT.write_text(report, encoding="utf-8")
print(report)
