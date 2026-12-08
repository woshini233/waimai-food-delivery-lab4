"""外卖点餐与配送系统（软件工程实验三）。

包结构：

* ``waimai.domain`` —— 实体、枚举、状态机、规则、异常（零外部依赖）
* ``waimai.ports`` —— IAuth / IStock / IOrderFlow / IDispatch / IPay 五个跨模块接口
* ``waimai.data`` —— SQLite 连接与事务、行↔实体映射、schema.sql、仓储
* ``waimai.services`` —— M1~M7 应用服务（用例编排、事务边界、权限）
* ``waimai.infra`` —— 配置、时钟、密码、审计、定时扫描、模拟支付网关
* ``waimai.ui`` —— PyQt5 界面（手写布局 + QSS）
"""

__version__ = "0.1.0"
__all__ = ["__version__"]
