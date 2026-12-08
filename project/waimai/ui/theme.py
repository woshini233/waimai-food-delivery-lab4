"""实验三桌面端设计 token（纯常量，无 Qt 依赖）。

设计 token 的唯一来源：实验二原型样式表
``实验1_外卖点餐\\实验2\\UI界面\\src\\common.css`` 的 ``:root`` 变量。
其中主色 #FF6B35、深色 #E8590C、浅底 #FFF1EC、文字 #1F2329 / #4E5969 / #86909C、
边框 #E5E6EB、浅灰底 #F2F3F5、状态五组（成功 / 信息 / 警示 / 危险 / 中性）、
圆角 12 / 8 / 4、正文 14px 均直接取自该文件；窗口底色 #F7F8FA 与表格交替行
#FAFBFC 是桌面端补充的近似值。

QSS 不支持 CSS 变量（var()）与 box-shadow，因此所有色值都以真实十六进制
常量在本模块给出，``ui/styles/app.qss`` 中的取值必须与本模块保持一致；
卡片阴影请在代码里用 ``QGraphicsDropShadowEffect``（见 SHADOW_* 常量）。

本模块只放常量：不导入 Qt、不导入 ``waimai.domain``，任何层都可以安全引用。
``STATUS_COLORS`` 的键与 ``domain.enums.OrderStatus`` 的中文取值完全一致
（待支付 / 已支付待接单 / 已接单制作中 / 待配送 / 配送中 / 已送达 / 已完成 /
已取消 / 退款中 / 已退款 / 配送失败），共 11 种。
"""

from __future__ import annotations

# ---------------------------------------------------------------------------
# 一、品牌色（common.css --primary / --primary-strong / --primary-light）
# ---------------------------------------------------------------------------
PRIMARY = "#FF6B35"            # --primary：主按钮、选中态、进度、金额
PRIMARY_STRONG = "#E8590C"     # --primary-strong：hover、强调文字
PRIMARY_LIGHT = "#FFF1EC"      # --primary-light：浅底、选中行、hover 底

# 以下三档为 QSS 交互态派生值（原色与白/黑混合近似，仅本文件定义一次）
PRIMARY_HOVER = PRIMARY_STRONG
PRIMARY_PRESSED = "#C94E0B"
PRIMARY_DISABLED = "#FFC2AD"

# ---------------------------------------------------------------------------
# 二、文字与结构（--t1~--t4 / --line / --split / --white / --bg）
# ---------------------------------------------------------------------------
TEXT_PRIMARY = "#1F2329"       # --t1：标题、正文强调
TEXT_SECONDARY = "#4E5969"     # --t2：正文、次按钮
TEXT_TERTIARY = "#86909C"      # --t3：辅助说明、表头、时间
TEXT_DISABLED = "#C9CDD4"      # --t4：占位、禁用
TEXT_INVERSE = "#FFFFFF"       # 主色/深底上的文字

BORDER = "#E5E6EB"             # --line：1px 边框、分割线
BG = "#F2F3F5"                 # --bg：浅灰底（表头、次级块、中性徽标）
APP_BG = "#F7F8FA"             # 窗口/页面底色（桌面上比 --bg 再浅一档）
SURFACE = "#FFFFFF"            # --white：卡片、输入框、导航底
SURFACE_ALT = "#FAFBFC"        # 表格交替行
SPLIT = "#F2F3F5"              # --split：内部细分隔线

# ---------------------------------------------------------------------------
# 三、状态色（common.css 状态组；每项为 (背景色, 文字色)）
# ---------------------------------------------------------------------------
SUCCESS = "#00B42A"
SUCCESS_BG = "#E8FFEA"
INFO = "#165DFF"
INFO_BG = "#E8F3FF"
WARN = "#FF7D00"
WARN_BG = "#FFF7E8"
DANGER = "#F53F3F"
DANGER_BG = "#FFECE8"
NEUTRAL = "#86909C"
NEUTRAL_BG = "#F2F3F5"

# 危险按钮交互态（派生值）
DANGER_HOVER = "#E12E2E"
DANGER_PRESSED = "#C42525"
DANGER_DISABLED = "#F9A9A9"

#: 11 种订单状态 → (徽标背景色, 徽标文字色)。
#: 键必须与 ``domain.enums.OrderStatus`` 的中文值逐字一致，页面不要另造文案。
STATUS_COLORS: dict[str, tuple[str, str]] = {
    "待支付": (WARN_BG, WARN),
    "已支付待接单": (WARN_BG, WARN),
    "已接单制作中": (INFO_BG, INFO),
    "待配送": (PRIMARY_LIGHT, PRIMARY_STRONG),
    "配送中": (PRIMARY_LIGHT, PRIMARY_STRONG),
    "已送达": (INFO_BG, INFO),
    "已完成": (SUCCESS_BG, SUCCESS),
    "已取消": (NEUTRAL_BG, NEUTRAL),
    "退款中": (WARN_BG, WARN),
    "已退款": (DANGER_BG, DANGER),
    "配送失败": (DANGER_BG, DANGER),
}

# ---------------------------------------------------------------------------
# 四、圆角（--r-card / --r-ctl / --r-badge）
# ---------------------------------------------------------------------------
RADIUS_CARD = 12
RADIUS_CONTROL = 8
RADIUS_BADGE = 4

# ---------------------------------------------------------------------------
# 五、字体（--font 的 Windows 首选；跨平台回退仅作注释，不承诺）
# ---------------------------------------------------------------------------
FONT_FAMILY = "Microsoft YaHei UI"
FONT_FAMILY_FALLBACKS = (FONT_FAMILY, "Microsoft YaHei", "SimHei")

# 字号：12 辅助 / 14 正文 / 16 小标题 / 20 页面标题
FONT_SIZE_SM = 12
FONT_SIZE_BASE = 14
FONT_SIZE_LG = 16
FONT_SIZE_XL = 20

# ---------------------------------------------------------------------------
# 六、间距与主要尺寸（4px 基数；尺寸与 app.qss 对应）
# ---------------------------------------------------------------------------
SPACING_XS = 4
SPACING_SM = 8
SPACING_MD = 12
SPACING_LG = 16
SPACING_XL = 24
SPACING_XXL = 32

NAV_WIDTH = 220             # 左侧导航固定宽（QListWidget#nav）
TOPBAR_HEIGHT = 64          # 顶部栏高（QWidget#topbar）
PAGE_MARGIN = 24            # 页面四周留白
CARD_PADDING = 16           # 卡片内边距
CARD_GAP = 16               # 卡片间距
CONTROL_HEIGHT = 40         # 输入框 / 主按钮高
BUTTON_HEIGHT_SM = 32       # 次按钮高
TABLE_ROW_HEIGHT = 40       # 表格行高（代码 setDefaultSectionSize）
BADGE_HEIGHT = 22           # 状态徽标高

# 卡片阴影参数（QSS 不支持 box-shadow，代码里构造
# QGraphicsDropShadowEffect(blurRadius=SHADOW_BLUR, offset=(0, 2))）
SHADOW_BLUR = 8
SHADOW_OFFSET_X = 0
SHADOW_OFFSET_Y = 2
SHADOW_COLOR = TEXT_PRIMARY
SHADOW_ALPHA = 15           # rgba(31,35,41,.06) → 约 15/255

# ---------------------------------------------------------------------------
# 七、objectName 常量（页面 setObjectName 后由 app.qss 命中对应规则）
# ---------------------------------------------------------------------------
OBJECT_NAV = "nav"
OBJECT_TOPBAR = "topbar"
OBJECT_PAGE = "page"
OBJECT_CARD = "card"
OBJECT_TITLE = "title"
OBJECT_SUBTITLE = "subtitle"
OBJECT_CAPTION = "caption"
OBJECT_MUTED = "muted"
OBJECT_EMPTY_HINT = "emptyHint"
OBJECT_STATUS_BADGE = "statusBadge"
OBJECT_BUTTON_PRIMARY = "primary"
OBJECT_BUTTON_OUTLINE = "outline"
OBJECT_BUTTON_DANGER = "danger"
OBJECT_BUTTON_LINK = "link"
OBJECT_BUTTON_LINK_DANGER = "linkDanger"
