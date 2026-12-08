"""一键重跑实验四全部测试并生成 UTF-8 证据文件（``实验4/test/evidence/*.txt``）。

在 ``实验4`` 目录或任意目录执行均可；脚本会切到 ``实验4/project`` 作为子进程工作目录，
与手工执行的命令完全一致。每个证据文件头部记录「命令行 + 退出码」，正文是完整输出，
报告中的数字都以此为准（禁止手改）。

用法::

    python 实验4\\test\\evidence\\make_evidence.py
"""

from __future__ import annotations

import os
import pathlib
import subprocess
import sys

HERE = pathlib.Path(__file__).resolve().parent
TEST_ROOT = HERE.parent                      # 实验4/test
EXPERIMENT_ROOT = TEST_ROOT.parent           # 实验4
PROJECT = EXPERIMENT_ROOT / "project"
PY = sys.executable
#: 装有 pytest-cov 的解释器（系统 python 只装了 coverage，没有 pytest-cov）。
PY_COV = pathlib.Path(r"F:\lab4-tools\Scripts\python.exe")


def run(argv: list[str], filename: str, expect_rc: int = 0) -> None:
    """执行命令并把 stdout/stderr 原样写入证据文件。"""
    env = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")
    proc = subprocess.run(argv, cwd=str(PROJECT), capture_output=True, env=env, check=False)
    rel = " ".join(argv).replace(str(PY), "python")
    text = f"$ {rel}\n(cwd={PROJECT}, exit={proc.returncode})\n\n"
    text += proc.stdout.decode("utf-8", "replace")
    if proc.stderr:
        text += "\n[stderr]\n" + proc.stderr.decode("utf-8", "replace")
    (HERE / filename).write_text(text, encoding="utf-8")
    status = "OK" if proc.returncode == expect_rc else f"UNEXPECTED(rc={proc.returncode})"
    print(f"{filename}: {status}")


def main() -> int:
    run([PY, "-m", "pytest", "..\\test\\unit", "-q", "-p", "no:cacheprovider"], "unit_recheck.txt")
    if PY_COV.is_file():
        run([str(PY_COV), "-m", "pytest", "..\\test\\unit", "-q",
             "--cov=waimai.domain.rules", "--cov-report=term-missing"],
            "unit_coverage_term.txt")
    run([PY, "-m", "pytest", "..\\test\\integration", "-v", "-p", "no:cacheprovider"],
        "integration_pass.txt")
    run([PY, "..\\test\\fuzz\\fuzzer.py", "--target", "legacy", "--execs", "20000", "--time", "60"],
        "fuzz_legacy.txt")
    run([PY, "..\\test\\fuzz\\fuzzer.py", "--target", "current", "--execs", "20000", "--time", "60",
         "--crash-dir", "..\\test\\fuzz\\corpus\\crashes_current"], "fuzz_current.txt")
    run([PY, "..\\test\\fuzz\\repro.py", "--target", "legacy", "--expect", "crash"],
        "repro_legacy.txt", expect_rc=1)
    run([PY, "..\\test\\fuzz\\repro.py", "--target", "current", "--expect", "safe"],
        "repro_current.txt")
    # 注意：不要额外加 -q——pyproject 的 addopts 已是 -q，叠加成 -qq 会让 pytest
    # 连最终统计行都不打印，证据里就看不出「N passed」。
    run([PY, "-m", "pytest", "tests", "-p", "no:cacheprovider"], "regression_project_tests.txt")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
