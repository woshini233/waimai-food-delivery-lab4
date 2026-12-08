"""从工具原始输出生成统一格式的 TP/FP 记录（analyze/<tool>/{true,false}_positive.json）。

运行：F:\\lab4-tools\\Scripts\\python.exe analyze\\_make_records.py
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]  # 实验4
RAW = ROOT / "analyze" / "_raw"

PROJECT = "project"
SCAN_TIME = {
    "bandit": "2026-12-09T02:47:23+08:00",
    "pylint": "2026-12-09T02:49:30+08:00",
    "crosshair": "2026-12-09T02:50:40+08:00",
}
COMMAND = {
    "bandit": (
        "bandit.exe -r 实验4\\project\\waimai -f json -o 实验4\\analyze\\bandit\\bandit.json"
        "（cwd=实验4\\project，PYTHONPATH=实验4\\project）"
    ),
    "pylint": (
        "pylint.exe waimai --output-format=json --jobs=1 --persistent=no"
        "（cwd=实验4\\project，PYTHONPATH=实验4\\project）"
    ),
    "crosshair": (
        "crosshair.exe check analyze\\crosshair\\{planted_flaws_spec.py, rules_before_fix_spec.py,"
        " rules_after_fix_spec.py} --per_condition_timeout=45（PYTHONPATH=实验4\\project）"
    ),
}
VERSION = {"bandit": "1.9.4", "pylint": "3.3.9", "crosshair": "0.0.116"}
TARGET = {
    "bandit": "project/waimai（55 个 .py + infra/planted_flaws.py）",
    "pylint": "project/waimai（含 planted_flaws.py）",
    "crosshair": "analyze/crosshair 下的契约副本（对应 project/waimai/domain/rules.py 与 infra/planted_flaws.py）",
}

# (相对文件, 行号, 规则) -> (CWE, planted_defect_id, classification, reason)
BANDIT_ANN: dict[tuple[str, int, str], tuple[str | None, str | None, str, str]] = {
    ("waimai/app.py", 85, "B110"): (
        None, None, "FP",
        "异常钩子内的兜底 `except Exception: pass`（防止处理异常的路径二次崩溃，"
        "且已有 pylint disable=broad-exception-caught），不构成安全缺陷 → 误报（代码风格项）。",
    ),
    ("waimai/data/repositories.py", 56, "B608"): (
        "CWE-89", None, "FP",
        "INSERT 语句的表名/列名来自仓储方法传入的代码内部常量字典，值全部走命名参数 "
        "`:name` 绑定，无任何用户输入拼进 SQL → 误报（B608 只看字符串拼接形态）。",
    ),
    ("waimai/data/repositories.py", 64, "B608"): (
        "CWE-89", None, "FP",
        "UPDATE 语句同上：表名/列名来自内部常量，`WHERE {key} = :__key` 的 key 由调用方代码固定，"
        "值均参数化 → 误报。",
    ),
    ("waimai/data/repositories.py", 158, "B608"): (
        "CWE-89", None, "FP",
        "f-string 只拼 `?` 占位符个数（`_placeholders(len(ACTIVE_STATUSES))`），"
        "状态值全部由 `?` 参数绑定 → 误报。",
    ),
    ("waimai/data/repositories.py", 240, "B608"): (
        "CWE-89", None, "FP",
        "WHERE 子句由硬编码条件串（`shop_id = ?`、`category = ?` 等）用 ` AND ` 拼成，"
        "所有用户输入均绑定参数 → 误报。",
    ),
    ("waimai/infra/planted_flaws.py", 13, "B403"): (
        None, None, "FP",
        "仅提示「导入 pickle 有安全含义」，import 语句本身不是缺陷（真正风险在 L63 的 "
        "pickle.loads，已由 B301 单独报告）→ 低价值噪声，判误报。",
    ),
    ("waimai/infra/planted_flaws.py", 17, "B404"): (
        None, None, "FP",
        "仅提示「导入 subprocess 有安全含义」，import 本身不是缺陷（真正风险在 L32 的 "
        "shell=True，已由 B602 单独报告）→ 低价值噪声，判误报。",
    ),
    ("waimai/infra/planted_flaws.py", 23, "B608"): (
        "CWE-89", "P1", "TP",
        "用户名被 f-string 直接拼进 SELECT 语句，`' OR '1'='1` 即可绕过条件 → 真实 SQL 注入。",
    ),
    ("waimai/infra/planted_flaws.py", 32, "B602"): (
        "CWE-78", "P2", "TP",
        "`subprocess.run(..., shell=True)` 且命令串由 `host` 拼接，`127.0.0.1 & whoami` 可执行任意命令 → 真实命令注入。",
    ),
    ("waimai/infra/planted_flaws.py", 50, "B324"): (
        "CWE-327", "P4", "TP", "MD5 已可被碰撞/彩虹表攻破，用于口令摘要属弱哈希。",
    ),
    ("waimai/infra/planted_flaws.py", 57, "B311"): (
        "CWE-330", "P5", "TP",
        "`random` 为 Mersenne Twister，非密码学安全，验证码可被预测（应使用 `secrets`）。",
    ),
    ("waimai/infra/planted_flaws.py", 63, "B301"): (
        "CWE-502", "P6", "TP",
        "对不可信 bytes 直接 `pickle.loads`，可构造恶意 `__reduce__` 执行任意代码 → 反序列化 RCE。",
    ),
    ("waimai/seed.py", 24, "B105"): (
        "CWE-798", None, "TP",
        "演示种子账号口令 `DEMO_PASSWORD='Passw0rd'` 硬编码在源码（演示用途但属真实凭证暴露，"
        "应走环境变量/交互输入）→ 真实缺陷（同 CWE-798）。",
    ),
    ("waimai/seed.py", 98, "B608"): (
        "CWE-89", None, "FP",
        "`DELETE FROM {table}` 的表名来自模块常量元组 `_DEMO_TABLES`（代码固定 6 张业务表），"
        "无外部输入 → 误报。",
    ),
    ("waimai/ui/login_window.py", 34, "B105"): (
        None, None, "FP",
        "`PASSWORD_HINT = \"密码需 8~32 位，且同时包含字母和数字\"` 是密码规则提示文本，"
        "被 Bandit 当作口令字面量 → 误报（规则只看字符串内容/变量名）。",
    ),
    ("waimai/ui/pages/admin_accounts.py", 48, "B105"): (
        "CWE-798", None, "TP",
        "员工初始口令常量 `DEFAULT_PASSWORD = \"Passw0rd\"` 硬编码，新员工口令可预测 → 真实缺陷（CWE-798）。",
    ),
}

CROSSHAIR_TP = [
    {
        "id": "CH-001",
        "file": "waimai/infra/planted_flaws.py",
        "line": 76,
        "rule": "ZeroDivisionError",
        "cwe": "CWE-369",
        "message": (
            "error: ZeroDivisionError:  when calling average_cents(0, 0)"
            "（检验副本 analyze/crosshair/planted_flaws_spec.py:80）"
        ),
        "planted_defect_id": "P8",
        "classification": "TP",
        "reason": "CrossHair 自动求解出反例 count=0 → ZeroDivisionError，是 P8 的直接证据；与人工复现 `average_cents(100, 0)` 一致。",
    },
]
CROSSHAIR_FP = [
    {
        "id": "CH-002",
        "file": "analyze/crosshair/rules_after_fix_spec.py",
        "line": 233,
        "rule": "CrossHair-internal-error:nothing-to-repeat",
        "cwe": None,
        "message": (
            "error: error: nothing to repeat at position 0 when calling "
            "parse_yuan_no_bare_error('0')"
        ),
        "planted_defect_id": None,
        "classification": "FP",
        "reason": (
            "CrossHair 0.0.116 对 `re` 模块（rules.py 的 AMOUNT_TEXT_PATTERN）符号化执行时报内部错误；"
            "实机调用 `parse_yuan('0')` 只抛 ValidationError('金额必须大于 0')（见规则单测与手工复现），"
            "不存在 'nothing to repeat' → 工具限制导致的误报。"
        ),
    },
]


def relpath(path: str) -> str:
    return path.replace("\\", "/").split("/project/", 1)[-1]


def main() -> None:
    bandit = json.loads((ROOT / "analyze/bandit/bandit.json").read_text(encoding="utf-8"))
    findings: dict[str, list[dict]] = {"TP": [], "FP": []}
    used = set()
    for index, item in enumerate(bandit["results"], start=1):
        key = (relpath(item["filename"]), item["line_number"], item["test_id"])
        if key not in BANDIT_ANN:
            raise SystemExit(f"未登记的 Bandit 结果：{key}")
        used.add(key)
        cwe, planted, cls, reason = BANDIT_ANN[key]
        findings[cls].append(
            {
                "id": f"B-{index:03d}",
                "file": key[0],
                "line": key[1],
                "rule": key[2],
                "cwe": cwe,
                "message": item["issue_text"].strip(),
                "planted_defect_id": planted,
                "classification": cls,
                "reason": reason,
            }
        )
    missing = set(BANDIT_ANN) - used
    if missing:
        raise SystemExit(f"登记了但本次扫描未出现：{sorted(missing)}")

    bandit_tp = {
        "tool": "bandit",
        "version": VERSION["bandit"],
        "command": COMMAND["bandit"],
        "scan_time": SCAN_TIME["bandit"],
        "target": TARGET["bandit"],
        "findings": findings["TP"],
    }
    bandit_fp = {**bandit_tp, "findings": findings["FP"]}

    pylint_raw = json.loads(
        (ROOT / "analyze/pylint/pylint.json").read_text(encoding="utf-8-sig")
    )
    pylint_tp = {
        "tool": "pylint",
        "version": VERSION["pylint"],
        "command": COMMAND["pylint"],
        "scan_time": SCAN_TIME["pylint"],
        "target": TARGET["pylint"],
        "findings": [
            {
                "id": f"P-{i:03d}",
                "file": item["path"].replace("\\", "/").replace("waimai/", "waimai/", 1),
                "line": item["line"],
                "rule": f"{item['message-id']}/{item['symbol']}",
                "cwe": "CWE-252",
                "message": item["message"],
                "planted_defect_id": "P2",
                "classification": "TP",
                "reason": (
                    "真实缺陷：`subprocess.run` 未显式 `check`，返回码被忽略（CWE-252）；"
                    "但它只是 P2 的相邻问题，并未识别出 CWE-78 命令注入语义，"
                    "故 CWE-78 仍计 Pylint 漏报。"
                ),
            }
            for i, item in enumerate(pylint_raw, start=1)
        ],
    }
    pylint_fp = {**pylint_tp, "findings": []}

    crosshair_tp = {
        "tool": "crosshair",
        "version": VERSION["crosshair"],
        "command": COMMAND["crosshair"],
        "scan_time": SCAN_TIME["crosshair"],
        "target": TARGET["crosshair"],
        "findings": CROSSHAIR_TP,
    }
    crosshair_fp = {**crosshair_tp, "findings": CROSSHAIR_FP}

    out = {
        "bandit/true_positive.json": bandit_tp,
        "bandit/false_positive.json": bandit_fp,
        "pylint/true_positive.json": pylint_tp,
        "pylint/false_positive.json": pylint_fp,
        "crosshair/true_positive.json": crosshair_tp,
        "crosshair/false_positive.json": crosshair_fp,
    }
    for name, payload in out.items():
        path = ROOT / "analyze" / name
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"{name}: TP={sum(1 for f in payload['findings'] if f['classification']=='TP')} "
              f"FP={sum(1 for f in payload['findings'] if f['classification']=='FP')}")


if __name__ == "__main__":
    main()
