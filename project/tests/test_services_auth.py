"""认证服务测试（M1，REQ-001/002/026/030）。

覆盖登录、登出、改密、注册、管理员建号/重置密码/停用与权限边界。
密码统一用真实 ``pbkdf2`` 摘要，避免测试绕过安全逻辑。
"""

from __future__ import annotations

import pytest

from waimai.domain.enums import Role
from waimai.domain.errors import (
    AuthError,
    PermissionDeniedError,
    ValidationError,
)
from waimai.infra.security import hash_password

PWD = "Abc12345"


def _user(factory, role: Role = Role.CUSTOMER, password: str = PWD, **kwargs):
    """建一个带真实密码摘要的用户。"""
    return factory.user(role, password_hash=hash_password(password), **kwargs)


def test_login_success_returns_session(auth, factory, logs) -> None:
    """手机号 + 密码登录成功：返回会话、写入登录日志。"""
    user = _user(factory)
    session = auth.login(user.phone, PWD)

    assert session.user_id == user.user_id
    assert session.name == user.name
    assert session.role is Role.CUSTOMER
    assert auth.current_session() is session
    assert any(log.action == "登录" for log in logs.search())


def test_login_wrong_password_rejects(auth, factory) -> None:
    """密码错误：统一提示，不泄露账号是否存在；不建立会话。"""
    user = _user(factory)
    with pytest.raises(AuthError, match="手机号或密码不正确"):
        auth.login(user.phone, "Wrong1234")
    with pytest.raises(AuthError, match="尚未登录"):
        auth.current_session()


def test_login_unknown_phone_rejects(auth) -> None:
    """未注册手机号与密码错误提示一致。"""
    with pytest.raises(AuthError, match="手机号或密码不正确"):
        auth.login("13800009999", PWD)


def test_login_disabled_account_rejects(auth, factory) -> None:
    """停用账号不能登录（REQ-002）。"""
    user = _user(factory, is_active=False)
    with pytest.raises(AuthError, match="已被停用"):
        auth.login(user.phone, PWD)


def test_courier_login_marks_online(auth, factory) -> None:
    """配送员登录自动置为在线（抢单前提）。"""
    courier = _user(factory, Role.COURIER, online=False)
    auth.login(courier.phone, PWD)
    assert factory.users.by_id(courier.user_id).online is True


def test_change_password_clears_must_change(auth, factory) -> None:
    """本人改密：新密码生效、清除首登改密标记、旧密码失效。"""
    user = _user(factory, must_change_password=True)
    session = auth.login(user.phone, PWD)

    refreshed = auth.change_password(session, PWD, "Newpass123")

    assert refreshed.must_change_password is False
    assert factory.users.by_id(user.user_id).must_change_password is False
    auth.login(user.phone, "Newpass123")
    with pytest.raises(AuthError, match="手机号或密码不正确"):
        auth.login(user.phone, PWD)


def test_change_password_wrong_old_rejected(auth, factory) -> None:
    user = _user(factory)
    session = auth.login(user.phone, PWD)
    with pytest.raises(AuthError, match="原密码不正确"):
        auth.change_password(session, "Wrong1234", "Newpass123")


def test_change_password_weak_new_rejected(auth, factory) -> None:
    """新密码必须 8~32 位且含字母和数字（REQ-002）。"""
    user = _user(factory)
    session = auth.login(user.phone, PWD)
    with pytest.raises(ValidationError, match="密码需 8~32 位"):
        auth.change_password(session, PWD, "12345678")


def test_change_password_same_rejected(auth, factory) -> None:
    user = _user(factory)
    session = auth.login(user.phone, PWD)
    with pytest.raises(ValidationError, match="不能与原密码相同"):
        auth.change_password(session, PWD, PWD)


def test_register_customer_auto_login(auth, factory) -> None:
    """顾客自助注册：地址必填、注册后直接登录、密码可复用。"""
    session = auth.register_customer(
        "13700000001", PWD, "新顾客", "南京市鼓楼区中山路 1 号"
    )

    assert session.role is Role.CUSTOMER
    saved = factory.users.by_phone("13700000001")
    assert saved is not None
    assert saved.default_address == "南京市鼓楼区中山路 1 号"
    assert auth.current_session() is session
    auth.login("13700000001", PWD)


def test_register_requires_address(auth) -> None:
    with pytest.raises(ValidationError, match="默认收货地址"):
        auth.register_customer("13700000002", PWD, "无地址顾客")


def test_register_weak_password_rejected(auth) -> None:
    with pytest.raises(ValidationError, match="密码需 8~32 位"):
        auth.register_customer("13700000003", "12345678", "弱密码", "地址")


def test_register_duplicate_phone_rejected(auth, factory) -> None:
    """重复手机号在服务层被拦下，不能以 sqlite3.IntegrityError 逃出 UI 槽。

    这是「注册页填完信息就卡死」的回归用例：唯一约束异常属于数据库层，UI 只
    ``except WaimaiError`` 接不住，必须由领域校验先给出可读提示。
    """
    existing = _user(factory)
    with pytest.raises(ValidationError, match="已注册"):
        auth.register_customer(existing.phone, PWD, "重名顾客", "南京市栖霞区 5 号")


@pytest.mark.parametrize("phone", ["1361234", "1361234567a", "23612345678", ""])
def test_register_phone_format_validated(auth, phone: str) -> None:
    """手机号格式非法（位数不足/含字母/非 1 开头）在写库前被拒。"""
    with pytest.raises(ValidationError, match="11 位手机号"):
        auth.register_customer(phone, PWD, "格式顾客", "南京市栖霞区 6 号")


def test_create_staff_duplicate_phone_rejected(auth, factory, session_of) -> None:
    """管理员建号也不能撞已有手机号（同样先查重再写库）。"""
    admin = _user(factory, Role.ADMIN)
    target = _user(factory)
    with pytest.raises(ValidationError, match="已注册"):
        auth.create_staff(
            session_of(admin), Role.COURIER, target.phone, "新骑手", PWD
        )


def test_create_staff_requires_admin(auth, factory, session_of) -> None:
    """非管理员建号被拒（接口层 RBAC，REQ-030）。"""
    merchant = _user(factory, Role.MERCHANT)
    with pytest.raises(PermissionDeniedError, match="没有"):
        auth.create_staff(
            session_of(merchant), Role.COURIER, "13700000004", "骑手", PWD
        )


def test_create_staff_courier_and_login(auth, factory, session_of) -> None:
    """管理员新建配送员账号，初始密码可登录。"""
    admin = _user(factory, Role.ADMIN)
    created = auth.create_staff(
        session_of(admin), Role.COURIER, "13700000005", "骑手小王", PWD
    )

    assert created.role is Role.COURIER
    session = auth.login("13700000005", PWD)
    assert session.role is Role.COURIER


def test_create_staff_cannot_create_customer(auth, factory, session_of) -> None:
    admin = _user(factory, Role.ADMIN)
    with pytest.raises(ValidationError, match="顾客账号请使用注册功能"):
        auth.create_staff(
            session_of(admin), Role.CUSTOMER, "13700000006", "顾客", PWD
        )


def test_reset_password_returns_initial_and_forces_change(
    auth, factory, session_of
) -> None:
    """管理员重置密码：返回初始密码、置位下次登录须改密。"""
    admin = _user(factory, Role.ADMIN)
    target = _user(factory)
    initial = auth.reset_password(session_of(admin), target.user_id)

    assert initial == f"wm{target.phone[-6:]}"
    saved = factory.users.by_id(target.user_id)
    assert saved.must_change_password is True
    session = auth.login(target.phone, initial)
    assert session.must_change_password is True


def test_reset_password_requires_admin(auth, factory, session_of) -> None:
    merchant = _user(factory, Role.MERCHANT)
    target = _user(factory)
    with pytest.raises(PermissionDeniedError):
        auth.reset_password(session_of(merchant), target.user_id)


def test_set_active_disables_login(auth, factory, session_of) -> None:
    """管理员停用账号后无法登录（REQ-026）。"""
    admin = _user(factory, Role.ADMIN)
    target = _user(factory)
    auth.set_active(session_of(admin), target.user_id, False)

    assert factory.users.by_id(target.user_id).is_active is False
    with pytest.raises(AuthError, match="已被停用"):
        auth.login(target.phone, PWD)


def test_admin_cannot_disable_self(auth, factory, session_of) -> None:
    admin = _user(factory, Role.ADMIN)
    with pytest.raises(ValidationError, match="不能停用自己"):
        auth.set_active(session_of(admin), admin.user_id, False)


def test_logout_clears_session_and_courier_offline(auth, factory) -> None:
    """登出后会话失效；配送员登出置离线。"""
    courier = _user(factory, Role.COURIER)
    auth.login(courier.phone, PWD)
    assert factory.users.by_id(courier.user_id).online is True

    auth.logout()

    with pytest.raises(AuthError, match="尚未登录"):
        auth.current_session()
    assert factory.users.by_id(courier.user_id).online is False


def test_list_users_requires_account_manage(auth, factory, session_of) -> None:
    admin = _user(factory, Role.ADMIN)
    _user(factory, Role.COURIER)
    users = auth.list_users(session_of(admin))
    assert {user.role for user in users} >= {Role.ADMIN, Role.COURIER}

    merchant = _user(factory, Role.MERCHANT)
    with pytest.raises(PermissionDeniedError):
        auth.list_users(session_of(merchant))
