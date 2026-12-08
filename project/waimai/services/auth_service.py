"""认证服务（M1）：登录、登出、改密、注册与账号管理（REQ-001/002/003/026）。

安全约定：

* 密码只以 ``pbkdf2_sha256`` 摘要落库，服务层不保存明文；
* 登录失败统一提示「手机号或密码不正确」，不泄露账号是否存在；
* 首登改密（``must_change_password``）由 UI 强制拦截，服务层只负责改密后清除标记；
* 改密需要旧密码，管理员重置密码不需要旧密码但会置位「下次登录须改密」。
"""

from __future__ import annotations

from waimai.data.database import Database
from waimai.data import mappers
from waimai.data.repositories import LogRepository, ShopRepository, UserRepository
from waimai.domain.entities import Admin, Customer, Courier, Merchant, OperationLog, Session, User
from waimai.domain.enums import Permission, Role
from waimai.domain.errors import AuthError, NotFoundError, ValidationError
from waimai.domain.rules import require_permission, validate_password, validate_phone
from waimai.infra.clock import Clock
from waimai.infra.ids import new_log_id
from waimai.infra.security import hash_password, verify_password
from waimai.ports import IAuth


class AuthService(IAuth):
    """登录与会话管理，同时承担账号的增删改查（M1 用户与权限）。"""

    def __init__(
        self,
        db: Database,
        users: UserRepository,
        shops: ShopRepository,
        logs: LogRepository,
        clock: Clock,
    ) -> None:
        self._db = db
        self._users = users
        self._shops = shops
        self._logs = logs
        self._clock = clock
        self._session: Session | None = None

    # ---- IAuth ----

    def login(self, phone: str, password: str) -> Session:
        """手机号 + 密码登录；成功后记录登录时间并返回会话。"""
        user = self._users.by_phone(phone)
        if user is None or not verify_password(password, user.password_hash):
            raise AuthError("手机号或密码不正确")
        if not user.can_login():
            raise AuthError("该账号已被停用，请联系平台管理员")
        moment = self._clock.now()
        with self._db.transaction():
            self._users.record_login(user.user_id, moment)
            if user.role is Role.COURIER:
                self._users.set_online(user.user_id, True)
            self._log(user, "登录")
        self._session = mappers.session_from_user(user, self.shop_id_for(user))
        return self._session

    def logout(self, session: Session | None = None) -> None:
        """登出：配送员置为离线。"""
        current = session or self._session
        if current is None:
            return
        with self._db.transaction():
            if current.role is Role.COURIER:
                self._users.set_online(current.user_id, False)
            self._log_user(current.user_id, current.role, "登出")
        self._session = None

    def change_password(
        self, session: Session, old_password: str, new_password: str
    ) -> Session:
        """本人改密：校验旧密码 + 新密码强度，成功后清除首登改密标记。"""
        user = self._users.by_id(session.user_id)
        if user is None:
            raise NotFoundError("账号不存在")
        if not verify_password(old_password, user.password_hash):
            raise AuthError("原密码不正确")
        validate_password(new_password)
        if old_password == new_password:
            raise ValidationError("新密码不能与原密码相同")
        with self._db.transaction():
            self._users.update_password(user.user_id, hash_password(new_password), False)
            self._log(user, "修改密码")
        refreshed = self._users.by_id(user.user_id)
        if refreshed is None:  # pragma: no cover - 事务内刚写入，理论不可达
            raise NotFoundError("账号不存在")
        self._session = mappers.session_from_user(refreshed, self.shop_id_for(refreshed))
        return self._session

    def current_session(self) -> Session:
        """取当前会话；未登录抛 :class:`AuthError`。"""
        if self._session is None:
            raise AuthError("尚未登录")
        return self._session

    # ---- 账号管理（M1） ----

    def register_customer(
        self, phone: str, password: str, name: str, address: str = ""
    ) -> Session:
        """顾客自助注册（REQ-001）；注册后直接登录。"""
        validate_password(password)
        validate_phone(phone)
        if self._users.by_phone(phone) is not None:
            raise ValidationError("该手机号已注册，请直接登录")
        if not address.strip():
            raise ValidationError("请填写默认收货地址")
        user = Customer(
            user_id="",
            phone=phone,
            name=name.strip(),
            password_hash=hash_password(password),
            default_address=address.strip(),
        )
        return self._create_and_login(user, password)

    def create_staff(
        self,
        admin_session: Session,
        role: Role,
        phone: str,
        name: str,
        password: str,
        shop_id: str = "",
    ) -> User:
        """平台管理员新建商家/配送员/管理员账号（REQ-026）。"""
        require_permission(admin_session, Permission.ACCOUNT_MANAGE)
        if role is Role.CUSTOMER:
            raise ValidationError("顾客账号请使用注册功能")
        validate_password(password)
        validate_phone(phone)
        if self._users.by_phone(phone) is not None:
            raise ValidationError("该手机号已注册，请直接使用或重置密码")
        user: User
        if role is Role.MERCHANT:
            user = Merchant(user_id="", phone=phone, name=name,
                            password_hash=hash_password(password), shop_id=shop_id)
        elif role is Role.COURIER:
            user = Courier(user_id="", phone=phone, name=name,
                           password_hash=hash_password(password))
        else:
            user = Admin(user_id="", phone=phone, name=name,
                         password_hash=hash_password(password))
        with self._db.transaction():
            user_id = self._users.create(user, user.password_hash)
            self._log_user(admin_session.user_id, admin_session.role,
                           f"新建{role.value}账号")
        created = self._users.by_id(user_id)
        if created is None:  # pragma: no cover
            raise NotFoundError("账号创建失败")
        return created

    def reset_password(self, admin_session: Session, user_id: str) -> str:
        """管理员重置密码为初始值，并置位「下次登录须改密」；返回初始密码。"""
        require_permission(admin_session, Permission.ACCOUNT_MANAGE)
        user = self._users.by_id(user_id)
        if user is None:
            raise NotFoundError("账号不存在")
        initial = f"wm{user.phone[-6:]}"
        validate_password(initial)
        with self._db.transaction():
            self._users.update_password(user_id, hash_password(initial), True)
            self._log_user(admin_session.user_id, admin_session.role, "重置密码")
        return initial

    def set_active(self, admin_session: Session, user_id: str, active: bool) -> None:
        """启用/停用账号（REQ-026）。"""
        require_permission(admin_session, Permission.ACCOUNT_MANAGE)
        if user_id == admin_session.user_id:
            raise ValidationError("不能停用自己的账号")
        with self._db.transaction():
            self._users.set_active(user_id, active)
            self._log_user(admin_session.user_id, admin_session.role,
                           "启用账号" if active else "停用账号")

    def list_users(self, session: Session, role: Role | None = None) -> list[User]:
        """账号列表（管理端账号页）；需要账号管理权限。"""
        require_permission(session, Permission.ACCOUNT_MANAGE)
        return self._users.list_users(role)

    # ---- 内部 ----

    def shop_id_for(self, user: User) -> str:
        """商家账号对应的店铺 ID（登录时注入会话，供权限校验用）。"""
        if user.role is Role.MERCHANT:
            return self._users.shop_id_for_owner(user.user_id)
        return ""

    def _create_and_login(self, user: User, password: str) -> Session:
        with self._db.transaction():
            user_id = self._users.create(user, user.password_hash)
            self._log_user(user_id, user.role, "注册")
        created = self._users.by_id(user_id)
        if created is None:  # pragma: no cover
            raise NotFoundError("注册失败")
        self._session = mappers.session_from_user(created, self.shop_id_for(created))
        if not verify_password(password, created.password_hash):  # pragma: no cover
            raise AuthError("注册后校验密码失败")
        return self._session

    def _log(self, user: User, action: str) -> None:
        self._log_user(user.user_id, user.role, action)

    def _log_user(self, user_id: str, role: Role, action: str) -> None:
        log = OperationLog(
            log_id=new_log_id(self._clock.now()),
            actor_id=user_id,
            actor_role=role,
            action=action,
            target_type="user",
            target_id=user_id,
            detail=action,
            created_at=self._clock.now(),
        )
        self._logs.append(log)
