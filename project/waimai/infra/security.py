"""密码哈希与校验。

不用明文、也不用可逆加密：``pbkdf2_hmac(sha256, 200000 次, 16 字节盐)``，
存储格式 ``pbkdf2_sha256$200000$盐$哈希``（与 Django 的默认体例一致，便于人工核对）。

盐每次随机生成；校验用 :func:`hmac.compare_digest` 做常量时间比较，避免计时侧信道。
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

#: 哈希算法与迭代次数（2024 年以后 OWASP 建议 PBKDF2-HMAC-SHA256 ≥ 60 万次；
#: 桌面单机演示取 20 万次，登录仍有约 0.1 秒延迟，够用且不拖慢演示）。
HASH_NAME = "sha256"
ITERATIONS = 200_000
SALT_BYTES = 16
PREFIX = "pbkdf2_sha256"


def hash_password(password: str) -> str:
    """把明文密码转成可入库的哈希串。"""
    if not password:
        raise ValueError("密码不能为空")
    salt = secrets.token_hex(SALT_BYTES)
    digest = hashlib.pbkdf2_hmac(HASH_NAME, password.encode("utf-8"),
                                 salt.encode("ascii"), ITERATIONS)
    return f"{PREFIX}${ITERATIONS}${salt}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    """常量时间校验密码；``stored`` 格式非法时返回 ``False`` 而不是抛异常。"""
    try:
        prefix, iterations_text, salt, digest_hex = stored.split("$")
        iterations = int(iterations_text)
    except (ValueError, AttributeError):
        return False
    if prefix != PREFIX or iterations <= 0:
        return False
    candidate = hashlib.pbkdf2_hmac(
        HASH_NAME, password.encode("utf-8"), salt.encode("ascii"), iterations
    )
    return hmac.compare_digest(candidate.hex(), digest_hex)


def needs_rehash(stored: str) -> bool:
    """哈希参数是否落后于当前配置（登录成功后可顺手升级）。"""
    try:
        prefix, iterations_text, _salt, _digest = stored.split("$")
    except (ValueError, AttributeError):
        return True
    return prefix != PREFIX or int(iterations_text) != ITERATIONS
