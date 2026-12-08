# 实验四：软件分析、测试与修复

本仓库是软件工程课程实验四的工作区。被测程序沿用实验三实现的「外卖点餐与配送系统」
（Python 3.12 + PyQt5 + SQLite），完整源码位于 [`project/`](project/)，其来源为
<https://github.com/woshini233/waimai-food-delivery-lab3>。

## 目录结构

```
实验4/
├── project/          被测项目源码（实验三程序，分层 ui → services → domain/data/infra）
├── analyze/          软件分析结果（每种工具一个目录，记录 true_positive / false_positive）
├── test/             软件测试记录（单元测试、集成测试、模糊测试、CI 证据）
├── 讨论/             开工前的方案讨论与缺陷候选清单
├── .github/workflows/ci.yml   GitHub Actions 持续集成配置
└── 报告/             （不在本次范围内）
```

## 项目怎么跑

```bat
cd project
.venv\Scripts\python.exe -m waimai
```

或双击 `project\启动.bat`。演示账号密码统一为 `Passw0rd`，详见 `project/README.md`。

## 实验四要做什么

1. **软件分析**：静态分析工具、大模型与形式化工具三条路线检测缺陷，评估真报/误报；
2. **软件测试**：单元测试与覆盖率、抽象 5 个以上模块的集成测试、模糊测试、GitHub Actions CI；
3. **缺陷修复**：依据上述结果定位并修复缺陷。

各部分的方案见 `讨论/`，结果见 `analyze/` 与 `test/`。
