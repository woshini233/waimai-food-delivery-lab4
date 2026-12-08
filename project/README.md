# 外卖点餐与配送系统（waimai）

软件工程课程实验三《软件实现与构建》的交付代码：把实验二设计的外卖点餐与配送系统 UML 模型，
用 **Python 3.12 + PyQt5** 手写实现为可运行的桌面应用（不使用 Qt Designer，不生成 `.ui`/`*_ui.py`）。

## 功能概览

四类角色（顾客 / 商家 / 配送员 / 平台管理员）登录后进入各自工作台，覆盖实验一需求 REQ-001~032：

- 顾客：浏览店铺与菜品、购物车、下单支付、订单跟踪、取消/退款申请、确认收货、评价
- 商家：接单/拒单、标记制作完成、改价申请、菜品与每日库存维护、配送超时提醒处理
- 配送员：抢单、取餐、送达、上报配送失败
- 平台管理员：账号管理、系统参数（超时未接单 5~60 分钟、自动完成 2~72 小时）、纠纷裁决、日志查询

核心业务规则：

- 订单 11 状态、16 条合法转换，全部经表驱动状态机 `OrderStateMachine` 迁移
- 下单即扣当日库存；**库存回补的唯一分界是「商家是否已标记制作完成」**（`manufactured_at IS NOT NULL`）
- 订单明细保存下单时的单价/菜名快照，与菜品主表彻底脱钩
- 下单用 `request_no` 幂等，事务内扣库存 + 建单 + 记日志，失败整体回滚
- 15 分钟超时未接单提醒、送达 24 小时自动完成由可注入时钟的定时扫描驱动

## 快速开始

```powershell
# 1) 准备环境（本机已装 PyQt5 的系统解释器可直接复用）
D:\python\python.exe -m venv --system-site-packages .venv
# .venv\pyvenv.cfg 中 include-system-site-packages = true

# 2) 安装开发依赖（已随仓库装好可跳过）
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"

# 3) 运行
.\.venv\Scripts\python.exe -m waimai

# 4) 质量门禁
.\.venv\Scripts\python.exe -m pylint waimai
.\.venv\Scripts\python.exe -m pytest -q --cov=waimai --cov-report=term-missing

# 5) 构建产物
.\.venv\Scripts\python.exe -m build
```

演示账号与密码见 `waimai/data/seed.py`（首次启动自动写入演示数据）。

## 目录结构

```
waimai/
├── app.py                 组合根：装配依赖、建库、启动登录窗
├── ports.py               IAuth / IStock / IOrderFlow / IDispatch / IPay 五个 ABC 接口
├── domain/                实体、11 状态枚举、表驱动状态机、业务规则、领域异常
├── data/                  SQLite 连接与事务、行↔实体映射、schema.sql、仓储实现
├── services/              M1~M7 七个应用服务（用例编排、事务边界、权限校验）
├── infra/                 配置、时钟、密码哈希、审计、定时扫描、模拟支付网关
└── ui/                    PyQt5 界面（手写布局 + QSS，零外部素材）
tests/                     单元测试（状态机/规则/服务）与集成测试（全链路）
docs/                      需求映射、AI 使用记录、REV 审查记录、测试计划、报告大纲
```

## 文档

- `docs/需求-模块-REQ映射.md`：REQ-001~032 → M1~M7 → 实现类 → 数据表
- `docs/AI使用记录.md`：六步流水线（需求→存根+规约→代码→测试）的提示词与产出
- `docs/REV人工审查记录.md`：逐条人工审查与修正记录
- `docs/测试计划.md` 与 `docs/报告大纲.md`
