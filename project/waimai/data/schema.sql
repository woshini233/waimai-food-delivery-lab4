-- ============================================================================
-- 外卖点餐与配送系统 · SQLite Schema（软件工程实验三）
--
-- 依据：实验一 requirements.md（REQ-001~032）
--       实验二 UML 类图（20 个类 → 16 张表，见 docs/需求-模块-REQ映射.md）
--
-- 全局约定：
--   * 金额一律 INTEGER，单位「分」；禁止浮点（REQ-008 价格快照、REQ-031 事务）
--   * 时间一律 TEXT，ISO8601 带时区（UTC），例：2026-11-10T15:30:00.123+00:00
--   * 布尔一律 INTEGER 0/1，并用 CHECK 兜底
--   * 枚举文本取值与 waimai/domain/enums.py 完全一致（中文枚举值）
--   * 11 种订单状态用 CHECK 约束在库层兜底（REQ-014 / REQ-024）
--   * 外键需在连接层开启：PRAGMA foreign_keys = ON（见 data/database.py）
--   * STRICT 表：禁止隐式类型转换，金额/时间写错类型会直接报错
--   * 本文件可重复执行（CREATE ... IF NOT EXISTS / INSERT OR IGNORE）
--
-- 设计要点（实现代码必须遵守）：
--   * 库存回补唯一分界 = orders.manufactured_at 是否为空（REQ-018），
--     不得用 orders.status 反推（状态到「退款中/配送失败」后已丢失该信息）
--   * 下单幂等键 = orders.request_no，同时写入 idempotency 表（REQ-021）
--   * 价格快照全量落在 order_items + orders 的费用字段，与 dishes 主表脱钩
-- ============================================================================

PRAGMA user_version = 1;  -- 迁移版本号，schema 变更时自增并配迁移脚本

-- ---------------------------------------------------------------------------
-- 1) users 用户（UML P1：User 抽象类 + Customer/Merchant/Courier/Admin 四个子类）
--    role 单表区分角色；REQ-001 四类用户统一账号密码登录
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS users (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    phone               TEXT    NOT NULL,
    role                TEXT    NOT NULL
        CHECK (role IN ('顾客', '商家', '配送员', '平台管理员')),   -- REQ-002
    password_hash       TEXT    NOT NULL,                            -- REQ-030 禁止明文
    display_name        TEXT    NOT NULL,
    default_address     TEXT,                                        -- 顾客默认收货地址
    is_active           INTEGER NOT NULL DEFAULT 1
        CHECK (is_active IN (0, 1)),                                 -- REQ-001 禁用账号不能登录
    must_change_password INTEGER NOT NULL DEFAULT 0
        CHECK (must_change_password IN (0, 1)),                      -- REQ-001 首登强制改密
    online              INTEGER NOT NULL DEFAULT 0
        CHECK (online IN (0, 1)),                                    -- 配送员在线状态（UML Courier）
    last_login_at       TEXT,
    created_at          TEXT    NOT NULL
        DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')),
    updated_at          TEXT    NOT NULL
        DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')),
    CHECK (length(phone) = 11),                                      -- 手机号即登录账号
    UNIQUE (phone)                                                   -- REQ-024 登录账号唯一
) STRICT;

-- ---------------------------------------------------------------------------
-- 2) shops 店铺（UML P2 Shop）；REQ-003 店铺信息与 4 种营业状态
--    一个商家只管理一家店（REQ-002），故 owner_id 唯一
--    配送费/打包费按店配置，下单时快照进 orders（REQ-008 实现扩展）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS shops (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    owner_id            INTEGER NOT NULL REFERENCES users (id),       -- 所属商家
    name                TEXT    NOT NULL,
    address             TEXT    NOT NULL,
    phone               TEXT    NOT NULL,
    business_hours      TEXT    NOT NULL DEFAULT '09:00-21:00',
    status              TEXT    NOT NULL DEFAULT '营业中'
        CHECK (status IN ('营业中', '休息中', '已打烊', '关店')),     -- REQ-003
    delivery_fee_cents  INTEGER NOT NULL DEFAULT 300
        CHECK (delivery_fee_cents >= 0),                             -- 配送费（分）
    packing_fee_cents   INTEGER NOT NULL DEFAULT 100
        CHECK (packing_fee_cents >= 0),                              -- 打包费（分）
    description         TEXT,
    created_at          TEXT    NOT NULL
        DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')),
    updated_at          TEXT    NOT NULL
        DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')),
    UNIQUE (owner_id)                                                -- 一商家一店（REQ-002）
) STRICT;

-- ---------------------------------------------------------------------------
-- 3) dishes 菜品（UML P2 Dish）；REQ-004 增删改、REQ-006 查询筛选
--    删除采用下架（is_available=0），保证历史订单快照可追溯（REQ-023）
--    price_cents 为「现价」，订单明细另存快照（REQ-008）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS dishes (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    shop_id             INTEGER NOT NULL REFERENCES shops (id),
    name                TEXT    NOT NULL,
    category            TEXT    NOT NULL DEFAULT '其他',
    description         TEXT,
    price_cents         INTEGER NOT NULL CHECK (price_cents >= 0),   -- 现价（分）
    image_path          TEXT,                                          -- 本地图片路径（OSS 简化为本地）
    is_available        INTEGER NOT NULL DEFAULT 1
        CHECK (is_available IN (0, 1)),                              -- 1=上架 0=下架
    sales_count         INTEGER NOT NULL DEFAULT 0
        CHECK (sales_count >= 0),                                    -- REQ-006 销量排序用
    created_at          TEXT    NOT NULL
        DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')),
    updated_at          TEXT    NOT NULL
        DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')),
    UNIQUE (shop_id, name),                                          -- 同店菜名唯一
    UNIQUE (id, shop_id)                                             -- 供 dish_stock 复合外键引用
) STRICT;

-- ---------------------------------------------------------------------------
-- 4) dish_stock 菜品每日库存（UML P2 DishStock）
--    REQ-005 库存=0 即售罄；REQ-009 下单即扣；REQ-024 同日同店同菜唯一
--    quantity 不得为负：扣减用 UPDATE ... WHERE quantity >= :n 原子防超卖
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS dish_stock (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    shop_id             INTEGER NOT NULL,
    dish_id             INTEGER NOT NULL,
    stock_date          TEXT    NOT NULL
        CHECK (stock_date GLOB '[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]'),  -- YYYY-MM-DD
    quantity            INTEGER NOT NULL CHECK (quantity >= 0),      -- 当日可售数（REQ-005）
    updated_at          TEXT    NOT NULL
        DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')),
    FOREIGN KEY (dish_id, shop_id) REFERENCES dishes (id, shop_id),   -- 菜品必须属于该店
    FOREIGN KEY (shop_id) REFERENCES shops (id),
    UNIQUE (shop_id, dish_id, stock_date)                            -- REQ-024
) STRICT;

-- ---------------------------------------------------------------------------
-- 5) carts 购物车（UML P3 Cart）；REQ-007
--    UML 为「顾客 1 -- 0..1 购物车」，故 customer_id 唯一；
--    跨店铺结算在服务层拦截「一次只能结算一家店铺」（见映射文档偏差说明）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS carts (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    customer_id         INTEGER NOT NULL UNIQUE REFERENCES users (id),
    created_at          TEXT    NOT NULL
        DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')),
    updated_at          TEXT    NOT NULL
        DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now'))
) STRICT;

-- ---------------------------------------------------------------------------
-- 6) cart_items 购物车项（UML P3 CartItem）；REQ-007 改数量/删除/合计
--    不存价格（价格以结算时二次校验的 dishes 现价为准）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS cart_items (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    cart_id             INTEGER NOT NULL REFERENCES carts (id) ON DELETE CASCADE,
    dish_id             INTEGER NOT NULL REFERENCES dishes (id),
    quantity            INTEGER NOT NULL CHECK (quantity > 0),
    added_at            TEXT    NOT NULL
        DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')),
    UNIQUE (cart_id, dish_id)
) STRICT;

-- ---------------------------------------------------------------------------
-- 7) orders 订单（UML P3 Order / OrderStatus）
--    REQ-008 费用快照；REQ-014 11 状态；REQ-021 request_no 幂等；
--    REQ-013/022/018/015 所需的四个关键时刻字段见下
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS orders (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    order_no            TEXT    NOT NULL UNIQUE,                      -- 对外展示单号（REQ-024 唯一）
    request_no          TEXT    NOT NULL UNIQUE,                      -- 幂等请求号（REQ-021）
    customer_id         INTEGER NOT NULL REFERENCES users (id),
    shop_id             INTEGER NOT NULL REFERENCES shops (id),
    courier_id          INTEGER REFERENCES users (id) ON DELETE SET NULL,  -- 冗余自 delivery_records，便于查询
    status              TEXT    NOT NULL
        CHECK (status IN (
            '待支付',        -- S1
            '已支付待接单',  -- S2
            '已接单制作中',  -- S3
            '待配送',        -- S4
            '配送中',        -- S5
            '已送达',        -- S6
            '已完成',        -- S7 终态
            '已取消',        -- S8 终态
            '退款中',        -- S9
            '已退款',        -- S10 终态
            '配送失败'       -- S11 终态
        )),                                                          -- REQ-014 库层兜底

    -- ===== 费用快照（REQ-008：与 dishes / shops 主表彻底脱钩）=====
    goods_total_cents   INTEGER NOT NULL CHECK (goods_total_cents >= 0),
    delivery_fee_cents  INTEGER NOT NULL CHECK (delivery_fee_cents >= 0),
    packing_fee_cents   INTEGER NOT NULL CHECK (packing_fee_cents >= 0),
    discount_cents      INTEGER NOT NULL DEFAULT 0 CHECK (discount_cents >= 0),
    payable_cents       INTEGER NOT NULL CHECK (payable_cents >= 0), -- 优惠后实付 = 商品+配送+打包-优惠
    payment_method      TEXT
        CHECK (payment_method IN ('支付宝', '微信支付', '余额支付')),  -- 模拟支付网关

    -- ===== 履约信息快照 =====
    address_snapshot    TEXT    NOT NULL,                             -- 下单时收货地址
    remark              TEXT,                                         -- 顾客备注
    cancel_reason       TEXT,                                         -- 取消/拒单原因（REQ-016/017）

    -- ===== 关键时刻（状态机与定时任务依赖，禁止用状态反推）=====
    created_at          TEXT    NOT NULL
        DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')),         -- 下单时间
    payment_deadline_at TEXT    NOT NULL,                             -- created_at + 待支付时限（默认 15 分钟，超时取消）
    paid_at             TEXT,                                         -- 支付成功（S1→S2）
    accepted_at         TEXT,                                         -- 商家接单（S2→S3，此刻价格锁死 REQ-015）
    manufactured_at     TEXT,                                         -- ★标记制作完成（S3→S4）REQ-018 回补唯一分界
    dispatch_ready_at   TEXT,                                         -- 进入待配送（REQ-013 15 分钟超时扫描基准，改派可重置）
    dispatch_timeout_notified_at TEXT,                                -- 已发超时提醒的时间（防重复刷提醒）
    delivered_at        TEXT,                                         -- 配送员送达（S5→S6，REQ-022 24h 自动完成基准）
    completed_at        TEXT,                                         -- 已完成（S6→S7）
    cancelled_at        TEXT,                                         -- 取消/拒单时刻（S1/S2/S3→S8）
    updated_at          TEXT    NOT NULL
        DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now'))
) STRICT;

-- ---------------------------------------------------------------------------
-- 8) order_items 订单明细（UML P3 OrderItem）
--    REQ-008 价格快照：菜名/单价/数量/小计全部存死；
--    REQ-023 订单明细 N:1 菜品（菜品删除后 dish_id 置空，快照仍在）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS order_items (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id            INTEGER NOT NULL REFERENCES orders (id) ON DELETE CASCADE,
    dish_id             INTEGER REFERENCES dishes (id) ON DELETE SET NULL,
    dish_name_snapshot  TEXT    NOT NULL,                             -- 菜名快照
    unit_price_cents    INTEGER NOT NULL CHECK (unit_price_cents >= 0),  -- 单价快照（分）
    quantity            INTEGER NOT NULL CHECK (quantity > 0),
    subtotal_cents      INTEGER NOT NULL CHECK (subtotal_cents >= 0),    -- 小计快照（分）
    CHECK (subtotal_cents = unit_price_cents * quantity),             -- 快照自洽
    UNIQUE (order_id, dish_id)                                        -- REQ-024 订单+菜品唯一
) STRICT;

-- ---------------------------------------------------------------------------
-- 9) price_change_requests 改价申请（UML P3 PriceChangeRequest）
--    REQ-015：仅「已支付待接单」可发起；顾客确认后生效（涨补差/降退回）；接单后锁死
--    同一订单同时只允许一条「待确认」申请（部分唯一索引见下）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS price_change_requests (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id            INTEGER NOT NULL REFERENCES orders (id),
    requested_by        INTEGER NOT NULL REFERENCES users (id),       -- 发起改价的商家
    old_payable_cents   INTEGER NOT NULL CHECK (old_payable_cents >= 0),
    new_payable_cents   INTEGER NOT NULL CHECK (new_payable_cents >= 0),
    status              TEXT    NOT NULL DEFAULT '待确认'
        CHECK (status IN ('待确认', '已同意', '已拒绝', '已失效')),
    reason              TEXT,
    created_at          TEXT    NOT NULL
        DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')),
    responded_at        TEXT                                          -- 顾客回应时间
) STRICT;

-- ---------------------------------------------------------------------------
-- 10) delivery_records 配送记录（UML P4 DeliveryRecord）；REQ-011/012/020
--     订单 1:0..1 配送记录（REQ-023/024），故 order_id 唯一
--     assign_type 区分「商家派单」与「抢单池抢单」（REQ-012）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS delivery_records (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id            INTEGER NOT NULL UNIQUE REFERENCES orders (id),
    courier_id          INTEGER NOT NULL REFERENCES users (id),
    assign_type         TEXT    NOT NULL CHECK (assign_type IN ('派单', '抢单')),
    status              TEXT    NOT NULL DEFAULT '待取餐'
        CHECK (status IN ('待取餐', '配送中', '已送达', '配送失败')),  -- 与订单状态同步（REQ-024）
    assigned_at         TEXT    NOT NULL
        DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')),
    picked_up_at        TEXT,                                         -- 取餐（S4→S5）
    delivered_at        TEXT,                                         -- 送达（S5→S6）
    failed_at           TEXT,                                         -- 配送失败时刻（REQ-020）
    failure_reason      TEXT,                                         -- 配送失败原因（REQ-020）
    created_at          TEXT    NOT NULL
        DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')),
    updated_at          TEXT    NOT NULL
        DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now'))
) STRICT;

-- ---------------------------------------------------------------------------
-- 11) refund_records 退款记录（UML P4 RefundRecord）
--     REQ-018：restock 由「是否已标记制作完成」决定，落库留证；
--     REQ-024：退款单号唯一
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS refund_records (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    refund_no           TEXT    NOT NULL UNIQUE,                      -- REQ-024 退款单号唯一
    order_id            INTEGER NOT NULL REFERENCES orders (id),
    amount_cents        INTEGER NOT NULL CHECK (amount_cents >= 0),
    refund_type         TEXT    NOT NULL
        CHECK (refund_type IN ('取消退款', '售后退款', '纠纷退款')),    -- 决定是否回补
    restock             INTEGER NOT NULL
        CHECK (restock IN (0, 1)),                                   -- ★REQ-018 分界结果（1=已回补）
    status              TEXT    NOT NULL DEFAULT '处理中'
        CHECK (status IN ('处理中', '已退款')),
    reason              TEXT,
    operator_id         INTEGER REFERENCES users (id),                -- 同意/裁决退款的人
    created_at          TEXT    NOT NULL
        DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')),
    refunded_at         TEXT                                          -- 退款到账（S9→S10）
) STRICT;

-- ---------------------------------------------------------------------------
-- 12) reviews 评价（UML P4 Review）；REQ-022 送达后可评价，订单 1:0..1 评价
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS reviews (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id            INTEGER NOT NULL UNIQUE REFERENCES orders (id),
    customer_id         INTEGER NOT NULL REFERENCES users (id),
    rating              INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 5),  -- 1~5 星
    content             TEXT,
    created_at          TEXT    NOT NULL
        DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now'))
) STRICT;

-- ---------------------------------------------------------------------------
-- 13) dispute_records 纠纷记录（UML P4 DisputeRecord）
--     REQ-019 地址异常、REQ-020 配送失败责任判定与追偿/补贴
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS dispute_records (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    order_id            INTEGER NOT NULL REFERENCES orders (id),
    dispute_type        TEXT    NOT NULL
        CHECK (dispute_type IN ('配送失败', '地址异常', '退款纠纷')),
    liable_party        TEXT
        CHECK (liable_party IN ('顾客', '商家', '配送员', '平台')),    -- REQ-020 责任方
    compensation_cents  INTEGER NOT NULL DEFAULT 0
        CHECK (compensation_cents >= 0),                              -- 向责任方追偿（分）
    subsidy_cents       INTEGER NOT NULL DEFAULT 0
        CHECK (subsidy_cents >= 0),                                   -- 平台补贴（分）
    reason              TEXT,                                         -- 上报/裁决说明
    raised_by           INTEGER REFERENCES users (id),                -- 上报人
    handled_by          INTEGER REFERENCES users (id),                -- 裁决管理员
    status              TEXT    NOT NULL DEFAULT '待处理'
        CHECK (status IN ('待处理', '已处理')),
    created_at          TEXT    NOT NULL
        DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')),
    resolved_at         TEXT
) STRICT;

-- ---------------------------------------------------------------------------
-- 14) operation_logs 操作日志（UML P4 OperationLog）；REQ-027/028
--     字段：操作人+角色、操作类型、操作对象、前后状态、时间、备注
--     order_id / shop_id 用于权限范围过滤（顾客看自己订单时间线、商家看本店日志）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS operation_logs (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    actor_id            INTEGER REFERENCES users (id),                -- 操作人（系统任务可为空）
    actor_role          TEXT
        CHECK (actor_role IS NULL OR actor_role IN ('顾客', '商家', '配送员', '平台管理员')),
    action              TEXT    NOT NULL,                             -- 操作类型（事件枚举值/权限码）
    target_type         TEXT    NOT NULL,                             -- 订单/菜品/店铺/账号/系统参数/纠纷/登录
    target_id           TEXT,                                         -- 对象 ID（统一 TEXT，兼容订单号等）
    success             INTEGER NOT NULL DEFAULT 1
        CHECK (success IN (0, 1)),                                   -- 操作是否成功（REQ-027 审计）
    order_id            INTEGER REFERENCES orders (id),               -- 订单相关日志的时间线
    shop_id             INTEGER REFERENCES shops (id),                -- 商家日志数据范围
    before_status       TEXT,                                         -- 操作前状态（可为空，如下单前）
    after_status        TEXT,                                         -- 操作后状态
    note                TEXT,                                         -- 备注原因（拒单/失败原因等）
    created_at          TEXT    NOT NULL
        DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now'))
) STRICT;

-- ---------------------------------------------------------------------------
-- 15) system_config 系统参数（UML P4 SystemConfig）；REQ-013/022
--     键值对存储；范围校验在 ConfigService（5~60 分钟、2~72 小时）
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS system_config (
    config_key          TEXT    PRIMARY KEY,
    config_value        TEXT    NOT NULL,
    value_type          TEXT    NOT NULL DEFAULT 'int'
        CHECK (value_type IN ('int', 'str', 'bool')),
    description         TEXT,
    updated_at          TEXT    NOT NULL
        DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now')),
    updated_by          INTEGER REFERENCES users (id)
) STRICT;

-- ---------------------------------------------------------------------------
-- 16) idempotency 幂等存储（UML 序列图 IdempotencyStore）；REQ-021
--     与 orders.request_no 双保险：先查此表命中则返回原订单，不再扣库存
-- ---------------------------------------------------------------------------
CREATE TABLE IF NOT EXISTS idempotency (
    request_no          TEXT    PRIMARY KEY,
    order_id            INTEGER NOT NULL REFERENCES orders (id),
    created_at          TEXT    NOT NULL
        DEFAULT (strftime('%Y-%m-%dT%H:%M:%f+00:00', 'now'))
) STRICT;

-- ---------------------------------------------------------------------------
-- 系统参数默认值（INSERT OR IGNORE：已存在不覆盖，可重复执行）
-- ---------------------------------------------------------------------------
INSERT OR IGNORE INTO system_config (config_key, config_value, value_type, description) VALUES
    ('order.pay_timeout_minutes',    '15', 'int',
     '待支付超时取消阈值（分钟），默认 15；范围 5~60、步长 1（REQ-014 待支付超时）'),
    ('order.accept_timeout_minutes', '15', 'int',
     '制作完成后超时未接单提醒阈值（分钟），默认 15；范围 5~60、步长 1（REQ-013）'),
    ('order.auto_complete_hours',    '24', 'int',
     '送达后自动完成时限（小时），默认 24；范围 2~72（REQ-022）');

-- ---------------------------------------------------------------------------
-- 索引
-- ---------------------------------------------------------------------------
-- 店铺 / 菜品
CREATE INDEX IF NOT EXISTS idx_dishes_shop          ON dishes (shop_id);
CREATE INDEX IF NOT EXISTS idx_dishes_shop_sales    ON dishes (shop_id, sales_count DESC);
CREATE INDEX IF NOT EXISTS idx_dishes_category      ON dishes (category);

-- 购物车
CREATE INDEX IF NOT EXISTS idx_cart_items_cart      ON cart_items (cart_id);

-- 订单：REQ-025 多条件查询（状态/时间/顾客/店铺/金额）与权限数据范围
CREATE INDEX IF NOT EXISTS idx_orders_customer      ON orders (customer_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_orders_shop          ON orders (shop_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_orders_courier       ON orders (courier_id);
CREATE INDEX IF NOT EXISTS idx_orders_status        ON orders (status);
CREATE INDEX IF NOT EXISTS idx_orders_created       ON orders (created_at DESC);

-- 定时扫描专用部分索引（只扫活跃状态，索引更小）
CREATE INDEX IF NOT EXISTS idx_orders_pending_pay
    ON orders (payment_deadline_at) WHERE status = '待支付';          -- 待支付超时取消
CREATE INDEX IF NOT EXISTS idx_orders_ready_dispatch
    ON orders (dispatch_ready_at) WHERE status = '待配送';            -- REQ-013 超时未接单
CREATE INDEX IF NOT EXISTS idx_orders_delivered
    ON orders (delivered_at) WHERE status = '已送达';                 -- REQ-022 24h 自动完成

-- 订单明细
CREATE INDEX IF NOT EXISTS idx_order_items_order    ON order_items (order_id);
CREATE INDEX IF NOT EXISTS idx_order_items_dish     ON order_items (dish_id);

-- 改价申请：同一订单只允许一条「待确认」（部分唯一索引，REQ-015）
CREATE INDEX IF NOT EXISTS idx_price_change_order   ON price_change_requests (order_id);
CREATE UNIQUE INDEX IF NOT EXISTS ux_price_change_pending
    ON price_change_requests (order_id) WHERE status = '待确认';

-- 配送记录（order_id 已有 UNIQUE 约束自带索引）
CREATE INDEX IF NOT EXISTS idx_delivery_courier     ON delivery_records (courier_id);
CREATE INDEX IF NOT EXISTS idx_delivery_status      ON delivery_records (status);

-- 退款 / 纠纷 / 评价
CREATE INDEX IF NOT EXISTS idx_refund_order         ON refund_records (order_id);
CREATE INDEX IF NOT EXISTS idx_dispute_order        ON dispute_records (order_id);
CREATE INDEX IF NOT EXISTS idx_dispute_status       ON dispute_records (status);

-- 操作日志：REQ-028 按人/类型/时间/订单查询
CREATE INDEX IF NOT EXISTS idx_logs_created         ON operation_logs (created_at DESC);
CREATE INDEX IF NOT EXISTS idx_logs_actor           ON operation_logs (actor_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_logs_order           ON operation_logs (order_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_logs_shop            ON operation_logs (shop_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_logs_action          ON operation_logs (action);
