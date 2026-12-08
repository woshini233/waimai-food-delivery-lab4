"""生成 CrossHair 标注副本（只写 analyze/crosshair/，不改项目源码）。"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]  # 实验4
OUT = Path(__file__).resolve().parent

WRAPPER = '''

def parse_yuan_no_bare_error(text: str) -> None:
    """parse_yuan 只应抛 ValidationError，不应让裸 ValueError/TypeError 逃逸。

    pre: True
    post: True
    """
    try:
        parse_yuan(text)
    except ValidationError:
        return
'''


def main() -> None:
    before = (OUT / "rules_before_fix.py").read_text(encoding="utf-8")
    (OUT / "rules_before_fix_spec.py").write_text(before + WRAPPER, encoding="utf-8")

    after = (ROOT / "project" / "waimai" / "domain" / "rules.py").read_text(encoding="utf-8")
    (OUT / "rules_after_fix_spec.py").write_text(after + WRAPPER, encoding="utf-8")

    planted_src = (ROOT / "project" / "waimai" / "infra" / "planted_flaws.py").read_text(
        encoding="utf-8"
    )
    planted = planted_src.replace(
        '    """计算客单价（分）（故意不判 count 为 0 的情况）。"""',
        '    """计算客单价（分）。\n\n    pre: True\n    post: True\n    """',
    )
    (OUT / "planted_flaws_spec.py").write_text(planted, encoding="utf-8")
    print("written:", sorted(p.name for p in OUT.glob("*_spec.py")))


if __name__ == "__main__":
    main()
