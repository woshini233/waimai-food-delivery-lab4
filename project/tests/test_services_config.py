"""系统参数服务测试（管理端参数页，REQ-013/022/029）。

覆盖读取默认值、管理员修改与审计日志、非管理员拒绝、未知键与范围校验。
"""

from __future__ import annotations

import pytest

from waimai.domain.enums import Role
from waimai.domain.errors import PermissionDeniedError, ValidationError
from waimai.domain.config_spec import (
    ACCEPT_TIMEOUT_KEY,
    AUTO_COMPLETE_KEY,
    PAY_TIMEOUT_KEY,
)


def _admin(factory):
    return factory.user(Role.ADMIN)


def test_all_configs_have_defaults(factory, config_svc) -> None:
    configs = config_svc.all_configs()

    by_key = {config.key: config.value for config in configs}
    assert by_key[PAY_TIMEOUT_KEY] == 15
    assert by_key[ACCEPT_TIMEOUT_KEY] == 15
    assert by_key[AUTO_COMPLETE_KEY] == 24
    assert all(config.description for config in configs)


def test_update_config_writes_log_and_takes_effect(
    factory, config_svc, session_of, logs
) -> None:
    admin = _admin(factory)
    session = session_of(admin)

    updated = config_svc.update(session, PAY_TIMEOUT_KEY, 30)

    assert updated.value == 30
    assert config_svc.pay_timeout_minutes() == 30
    assert any(log.action == "config.update" for log in logs.search(action="config.update"))
    assert config_svc.describe(PAY_TIMEOUT_KEY).endswith("（5~60）")


def test_update_requires_admin(factory, config_svc, session_of) -> None:
    merchant = factory.user(Role.MERCHANT)

    with pytest.raises(PermissionDeniedError):
        config_svc.update(session_of(merchant), PAY_TIMEOUT_KEY, 20)


def test_update_unknown_key(factory, config_svc, session_of) -> None:
    admin = session_of(_admin(factory))

    with pytest.raises(ValidationError, match="未知的系统参数"):
        config_svc.update(admin, "order.not.exist", 10)


@pytest.mark.parametrize(
    ("key", "value"),
    [
        (PAY_TIMEOUT_KEY, 4),
        (PAY_TIMEOUT_KEY, 61),
        (ACCEPT_TIMEOUT_KEY, 0),
        (AUTO_COMPLETE_KEY, 1),
        (AUTO_COMPLETE_KEY, 73),
    ],
)
def test_update_rejects_out_of_range(factory, config_svc, session_of, key, value) -> None:
    admin = session_of(_admin(factory))

    with pytest.raises(ValidationError, match="必须在"):
        config_svc.update(admin, key, value)


def test_describe_and_now(factory, config_svc, session_of) -> None:
    assert config_svc.describe(PAY_TIMEOUT_KEY).endswith("（5~60）")
    assert config_svc.describe("order.not.exist") == ""
    assert config_svc.now() == factory.clock.now()
    assert config_svc.accept_timeout_minutes() == 15
    assert config_svc.auto_complete_hours() == 24
