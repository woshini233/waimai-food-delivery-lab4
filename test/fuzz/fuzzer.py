"""纯 Python 覆盖率引导模糊测试器（实验四·软件测试 3 模糊测试）。

背景：手册推荐 afl++，但 afl++ 只能跑在 Linux/WSL；Windows 上 Python 没有
Atheris。本机（Windows + Python 3.12）按 AFL 的核心思想实现一个等价的最小 fuzzer：

1. 从种子语料出发，对输入字符串做随机变异（插入/删除/替换/复制/字典 token）；
2. 用 ``sys.settrace`` 统计目标函数执行的**行间跳转边**（(前一行, 当前行) 二元组，
   即 AFL 的 edge 语义），并记录本次是否命中新边；
3. 命中新边的输入加入语料（与 afl 的 queue 一致），继续变异；
4. 捕获「非预期异常」（本目标只允许 ``ValidationError``）与超时，把触发输入写入
   ``corpus/crashes/crash_NNNN.txt``，并把异常类型/消息/堆栈写入同名 ``.meta.txt``。

为什么不用 ``coverage`` 的 API 做逐次反馈：``coverage.Coverage.get_data()`` 每次
调用都要复制并规范化整份数据，实测 46 ms/次，20000 次需要 15 分钟，无法在实验
时限内完成；``sys.settrace`` 只对目标文件的行事件开追，约 0.1 ms/次，且能精确
归因到「哪一次输入命中了新边」。覆盖率报告仍由 coverage.py 产出（见测试报告）。

靶场二选一（``--target``）：
* ``legacy``  —— 修复前实现 ``legacy_parse_yuan.py``（应发现 D-1 nan 崩溃）；
* ``current`` —— 当前实现 ``project/waimai/domain/rules.py::parse_yuan``（应 0 崩溃）。

用法（在 project 目录或实验4目录下执行均可，路径按脚本自身位置解析）::

    python ..\\test\\fuzz\\fuzzer.py --target legacy  --execs 20000 --time 60
    python ..\\test\\fuzz\\fuzzer.py --target current --execs 20000 --time 60
    python ..\\test\\fuzz\\repro.py  --target legacy
"""

from __future__ import annotations

import argparse
import json
import os
import pathlib
import random
import sys
import tempfile
import time
import traceback

HERE = pathlib.Path(__file__).resolve().parent
PROJECT_ROOT = HERE.parents[1] / "project"          # 实验4/test/fuzz -> 实验4/project
CORPUS_DIR = HERE / "corpus"
SEED_DIR = CORPUS_DIR / "seeds"
CRASH_DIR = CORPUS_DIR / "crashes"

if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

from waimai.domain.errors import ValidationError  # noqa: E402  (需先设置 sys.path)

#: 变异字符表：数字、正负号、科学计数法、nan/inf 字母、全角符号、中文单位等。
CHARSET = "0123456789.-+eE nNaAiIfF,;:_ab￥$% \t元分"
#: 字典 token（AFL 的 ``-x dict.txt`` 等价物）。
TOKENS = [
    "nan", "NaN", "inf", "-inf", "1e3", "1e999", "0.005", "1.005", "0.004",
    "100000", "100000.01", "99999.99", "12.345", "0.01", "￥", " ",
]

TARGETS = {
    # target 名: (目标文件, 模块名, 函数名)
    "legacy": (HERE / "legacy_parse_yuan.py", "legacy_parse_yuan", "parse_yuan"),
    "current": (
        PROJECT_ROOT / "waimai" / "domain" / "rules.py",
        "waimai.domain.rules",
        "parse_yuan",
    ),
}


def resolve_target(name: str):
    """返回 (callable, 被插桩文件路径)。"""
    path, module_name, func_name = TARGETS[name]
    module = __import__(module_name, fromlist=[func_name])
    return getattr(module, func_name), path


def mutate(base: str, rng: random.Random) -> str:
    """对一条输入做 1~3 次随机变异（AFL havoc 的简化版）。"""
    text = base
    for _ in range(rng.randint(1, 3)):
        op = rng.random()
        if op < 0.30:  # 插入字符 / 字典 token
            token = rng.choice(TOKENS) if rng.random() < 0.25 else rng.choice(CHARSET)
            pos = rng.randint(0, len(text))
            text = text[:pos] + token + text[pos:]
        elif op < 0.50 and text:  # 删除一段
            start = rng.randrange(len(text))
            end = min(len(text), start + rng.randint(1, 4))
            text = text[:start] + text[end:]
        elif op < 0.70 and text:  # 替换一个字符
            pos = rng.randrange(len(text))
            text = text[:pos] + rng.choice(CHARSET) + text[pos + 1:]
        elif op < 0.85 and text:  # 复制一段（制造超长输入）
            start = rng.randrange(len(text))
            end = min(len(text), start + rng.randint(1, 6))
            pos = rng.randint(0, len(text))
            text = text[:pos] + text[start:end] + text[pos:]
        elif text:  # 截断
            text = text[: rng.randrange(len(text))]
        if len(text) > 2048:  # 防止语料无限膨胀
            text = text[:2048]
    return text


class EdgeTracer:
    """用 ``sys.settrace`` 统计目标文件的「行 → 行」跳转边（AFL edge 语义）。"""

    def __init__(self, target_path: pathlib.Path) -> None:
        self._filename = os.path.normcase(os.path.abspath(str(target_path)))
        self.edges: set[tuple[int, int]] = set()
        self.covered_lines: set[int] = set()
        self._last: int | None = None

    # -- 追踪器 ---------------------------------------------------------
    def trace(self, frame, event, arg):  # noqa: ARG002  (settrace 签名固定)
        if os.path.normcase(frame.f_code.co_filename) != self._filename:
            return None
        if event == "line":
            current = frame.f_lineno
            self.covered_lines.add(current)
            if self._last is not None and self._last != current:
                self.edges.add((self._last, current))
            self._last = current
            return self.trace
        if event == "exception":
            return self.trace
        return self.trace  # call / return / opcode：继续跟踪目标帧

    # -- 生命周期 -------------------------------------------------------
    def begin(self) -> None:
        """每次执行前重置「上一行」，避免跨输入拼接出伪边。"""
        self._last = None

    def start(self) -> None:
        sys.settrace(self.trace)

    def stop(self) -> None:
        sys.settrace(None)


def load_seeds() -> list[str]:
    seeds = ["12.50", "0.01", "100000", "0.005", "1e3", "nan", "inf", " ￥ 25.5 ", "abc", "12.345"]
    if SEED_DIR.is_dir():
        for path in sorted(SEED_DIR.glob("*.txt")):
            seeds.append(path.read_text(encoding="utf-8"))
    unique = list(dict.fromkeys(seeds))
    return unique or [""]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="覆盖率引导模糊测试器（parse_yuan 靶场）")
    parser.add_argument("--target", choices=sorted(TARGETS), default="current")
    parser.add_argument("--execs", type=int, default=20000, help="最大执行次数")
    parser.add_argument("--time", type=float, default=60.0, help="最大运行秒数")
    parser.add_argument("--seed", type=int, default=20261209, help="随机种子（保证可复现）")
    parser.add_argument("--exec-timeout", type=float, default=2.0, help="单次执行超时秒数，0=关闭")
    parser.add_argument("--max-crashes", type=int, default=50)
    parser.add_argument("--crash-dir", type=pathlib.Path, default=CRASH_DIR)
    args = parser.parse_args(argv)

    rng = random.Random(args.seed)
    target, target_path = resolve_target(args.target)
    print(f"[fuzz] target={args.target} file={target_path}")
    print(f"[fuzz] execs<={args.execs} time<={args.time}s seed={args.seed} "
          f"exec_timeout={args.exec_timeout}s")

    args.crash_dir.mkdir(parents=True, exist_ok=True)
    # 清掉上一轮同名崩溃文件，避免统计串台（只删 crash_*.txt / *.meta.txt）
    for old in list(args.crash_dir.glob("crash_*.txt")) + list(args.crash_dir.glob("*.meta.txt")):
        old.unlink(missing_ok=True)

    seeds = load_seeds()
    corpus: list[str] = list(seeds)
    tracer = EdgeTracer(target_path)
    seen_edges: set[tuple[int, int]] = set()
    crash_keys: set[tuple[str, str]] = set()
    crashes_saved = 0
    executions = 0
    invalid_inputs = 0
    start = time.perf_counter()

    tracer.start()
    try:
        while executions < args.execs and time.perf_counter() - start < args.time:
            text = mutate(rng.choice(corpus), rng)
            executions += 1
            crash: tuple[str, str, str] | None = None  # (类型, 消息, 堆栈)
            exec_start = time.perf_counter()
            tracer.begin()
            try:
                target(text)
            except ValidationError:
                invalid_inputs += 1
            except Exception as exc:  # noqa: BLE001  (fuzz 需要捕获一切非预期异常)
                crash = (type(exc).__name__, str(exc), traceback.format_exc())
            duration = time.perf_counter() - exec_start
            if crash is None and args.exec_timeout > 0 and duration > args.exec_timeout:
                # Windows 没有 SIGALRM，无法中断真正的死循环；此处对「慢但返回」的
                # 调用做超时判定。本靶场是纯函数，不存在死循环，故该兜底足够。
                crash = ("TimeoutError", f"单次执行耗时 {duration:.3f}s > {args.exec_timeout}s", "")

            if crash is not None:
                key = (crash[0], crash[1])
                if key not in crash_keys and crashes_saved < args.max_crashes:
                    crash_keys.add(key)
                    crashes_saved += 1
                    stem = f"crash_{crashes_saved:04d}"
                    (args.crash_dir / f"{stem}.txt").write_text(text, encoding="utf-8")
                    (args.crash_dir / f"{stem}.meta.txt").write_text(
                        "input_repr=%r\nexception=%s\nmessage=%s\nseed=%d\n"
                        "target=%s\nexec_duration=%.6fs\n\n%s"
                        % (text, crash[0], crash[1], args.seed, args.target, duration, crash[2]),
                        encoding="utf-8",
                    )
                    print(f"[fuzz] CRASH #{crashes_saved} {crash[0]}: {crash[1][:120]!r} "
                          f"input={text!r}")

            # 覆盖率反馈：出现新边则把输入加入语料
            new_edges = tracer.edges - seen_edges
            if new_edges:
                seen_edges |= tracer.edges
                if text not in corpus:
                    corpus.append(text)
    finally:
        tracer.stop()

    summary = {
        "target": args.target,
        "target_file": str(target_path),
        "seed": args.seed,
        "executions": executions,
        "elapsed_sec": round(time.perf_counter() - start, 2),
        "seeds": len(seeds),
        "corpus_size": len(corpus),
        "edges_found": len(tracer.edges),
        "lines_covered": len(tracer.covered_lines),
        "validation_rejections": invalid_inputs,
        "crashes": crashes_saved,
        "crash_signatures": [list(key) for key in sorted(crash_keys)],
        "crash_dir": str(args.crash_dir),
    }
    print("RESULT " + json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
