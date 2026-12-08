# 实验四：软件分析、测试与修复

被测系统是实验三实现的外卖点餐与配送系统（Python 3.12 + PyQt5 + SQLite），源码在
`project/`，本目录其余内容都是实验四新增的分析、测试与修复材料。

## 目录结构

| 路径 | 内容 |
|---|---|
| `project/` | 被测系统源码（`waimai/` 分层包 + 实验三的 `tests/` 回归用例 + `lab3-AI/` 协作记录），与实验三仓库一致，仅打了缺陷修复补丁 |
| `project/waimai/infra/planted_flaws.py` | 为「评估工具能否检出已知缺陷」特意植入的 8 个脆弱函数（P1~P8），运行时不导入，不参与业务 |
| `analyze/` | 软件分析：`分析报告.md`、`planted/植入缺陷清单.md`、三个工具各自的 `true_positive.json` / `false_positive.json`、原始输出与生成脚本 |
| `test/unit/` | 单元测试：`test_price_parser.py`（函数 `parse_yuan`，T01~T30） |
| `test/integration/` | 集成测试：`test_order_lifecycle.py`（订单全生命周期，串起 8 个模块，真实 SQLite 无 mock） |
| `test/fuzz/` | 模糊测试：覆盖率引导的纯 Python fuzzer、未修复版 `legacy_parse_yuan.py`、语料与崩溃复现脚本 |
| `test/evidence/` | 所有测试的原始输出（UTF-8，`make_evidence.py` 一键重跑） |
| `fix/缺陷修复说明.md` | 5 个真实缺陷的定位、修复与回归证据 |
| `讨论/` | 开工前的方案讨论（总体方案、环境探测、缺陷候选清单） |
| `.github/workflows/ci.yml` | GitHub Actions：pylint + bandit + 回归测试 + 实验四单测/集成 + fuzz 冒烟 |

## 环境

- Python 3.12.6；测试依赖 pytest 9.0.2，覆盖率用 coverage 7.15.2 / pytest-cov 7.1.0。
- 分析工具：pylint 3.3.9、bandit 1.9.4、crosshair-tool 0.0.116（+ z3 5.5.0.0）。
- 本机把分析工具装在独立虚拟环境 `F:\lab4-tools`（D: 盘空间不足），系统 Python 只装测试依赖；CI 里则全部用 pip 安装。

## 如何复现

```powershell
# 0) 进入实验四目录
cd "实验4"

# 1) 软件分析（三个工具 + 记录生成）
F:\lab4-tools\Scripts\pylint project/waimai --score=y
F:\lab4-tools\Scripts\bandit -r project/waimai -f json -o analyze/bandit/bandit.json
F:\lab4-tools\Scripts\crosshair check project/waimai/infra/planted_flaws.py
python analyze/_make_records.py          # 重新生成 true/false_positive.json

# 2) 单元测试与覆盖率（函数级 100% 语句/分支）
python test/evidence/make_evidence.py    # 一键生成 test/evidence/*.txt

# 3) 集成测试
cd project
python -m pytest ..\test\integration -v -p no:cacheprovider

# 4) 模糊测试（legacy 目标应复现 NaN 崩溃，current 目标应 0 崩溃）
python ..\test\fuzz\fuzzer.py --target legacy --execs 20000 --time 60
python ..\test\fuzz\fuzzer.py --target current --execs 20000 --time 60
python ..\test\fuzz\repro.py --target legacy --expect crash

# 5) 实验三回归（520 例）
python -m pytest tests -q -p no:cacheprovider
```

## 结论速览

- 静态分析：Bandit 对 8 个植入缺陷检出 5 个（TP 7 / FP 9，精度 43.8%），Pylint 检出 0 个但误报 0，CrossHair 检出 1 个（反例 `average_cents(0, 0)`）；三个工具都漏掉的语义缺陷由大模型审查补上（详见 `analyze/分析报告.md`）。
- 测试：单元测试 32 例、函数级覆盖率 100%；集成测试 5 例覆盖 8 个模块；模糊测试在未修复版上复现 `ValueError: cannot convert float NaN to integer`，修复后 20000 次执行 0 崩溃。
- 修复：真实缺陷 5 个（D2 重名菜品异常越界、D8 抢单竞态、D11 下单幂等竞态、D3 营业额统计口径、D5 下架菜品仍可下单），另修 `parse_yuan` 浮点解析缺陷（D1）；新增回归用例 7 条，实验三 + 实验四合计 520 例全过。

## 提交包

`实验4_241220091_邓兴宇.zip`，结构为
`实验4_241220091_邓兴宇/{README.md, project/, analyze/, test/, fix/, .github/}`。
