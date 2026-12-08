"""模糊测试崩溃复现器（实验四·软件测试 3）。

逐个回放 ``fuzzer.py`` 保存的崩溃输入 ``corpus/crashes/crash_NNNN.txt``：
在修复前的靶场（``--target legacy``）上应抛出未捕获异常，在修复后的实现
（``--target current``）上应被合法拒绝（``ValidationError``）或返回整数分。

用法::

    python repro.py --target legacy    # 期望复现崩溃（退出码 1，因为确有崩溃）
    python repro.py --target current   # 期望 0 崩溃（退出码 0）

每条记录都会打印「输入 repr → 结果」，崩溃时打印完整堆栈，便于把堆栈贴进报告。
"""

from __future__ import annotations

import argparse
import pathlib
import sys
import traceback

from fuzzer import CRASH_DIR, resolve_target

if str(pathlib.Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))

from waimai.domain.errors import ValidationError  # noqa: E402


def replay(target_name: str, crash_dir: pathlib.Path) -> tuple[int, int]:
    """返回 (崩溃条数, 合法拒绝条数)。"""
    target, target_path = resolve_target(target_name)
    files = sorted(
        path for path in crash_dir.glob("crash_*.txt") if not path.name.endswith(".meta.txt")
    )
    if not files:
        print(f"[repro] 在 {crash_dir} 下没找到 crash_*.txt，先运行 fuzzer.py")
        return 0, 0
    print(f"[repro] target={target_name} ({target_path}) 崩溃用例 {len(files)} 条")
    crashes = rejected = 0
    for path in files:
        text = path.read_text(encoding="utf-8")
        try:
            result = target(text)
            print(f"[repro] {path.name}: SAFE 返回 {result!r}  input={text!r}")
        except ValidationError as exc:
            rejected += 1
            print(f"[repro] {path.name}: REJECTED(ValidationError: {exc})  input={text!r}")
        except Exception as exc:  # noqa: BLE001  (复现就是要看崩溃)
            crashes += 1
            print(f"[repro] {path.name}: CRASH {type(exc).__name__}: {exc}  input={text!r}")
            traceback.print_exc()
    print(f"[repro] 汇总：崩溃 {crashes} 条 / 合法拒绝 {rejected} 条 / 共 {len(files)} 条")
    return crashes, rejected


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="回放模糊测试保存的崩溃用例")
    parser.add_argument("--target", choices=["legacy", "current"], default="legacy")
    parser.add_argument("--crash-dir", type=pathlib.Path, default=CRASH_DIR)
    parser.add_argument("--expect", choices=["crash", "safe"], default=None,
                        help="期望结果：crash=至少 1 条崩溃；safe=0 条崩溃")
    args = parser.parse_args(argv)

    crashes, rejected = replay(args.target, args.crash_dir)
    if args.expect == "crash" and crashes == 0:
        print("[repro] 期望崩溃但没有复现，判定失败")
        return 1
    if args.expect == "safe" and crashes != 0:
        print("[repro] 期望 0 崩溃但仍有崩溃，判定失败")
        return 1
    # 复现到崩溃时返回 1（与非零退出码对应），便于 CI / 脚本判断
    return 1 if crashes else 0


if __name__ == "__main__":
    raise SystemExit(main())
