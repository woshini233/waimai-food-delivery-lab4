"""实验四：故意植入缺陷的演示模块（只用于静态分析实验，禁止用于生产环境）。

每个函数只演示一种缺陷，函数上方的 ``[PLANTED CWE-xxx]`` 注释标明缺陷类型，
便于 Pylint / Bandit / CrossHair / 大模型四种手段逐条对照检出情况。

说明：本模块**不参与业务调用**，也不改 waimai 原有逻辑；实验三主分支的
真实源码保持干净（见 实验4\\分析报告.md 的 Git 流程）。
"""
from __future__ import annotations

import hashlib
import os
import pickle
import random
import sqlite3
import string
import subprocess


# [PLANTED CWE-89] SQL 注入：用户名被 f-string 直接拼进 SQL 语句。
def query_user(conn: sqlite3.Connection, username: str) -> list:
    """按用户名查询用户（故意使用字符串拼接 SQL）。"""
    sql = f"SELECT id, username, password_hash FROM users WHERE username = '{username}'"
    return conn.execute(sql).fetchall()


# [PLANTED CWE-78] 命令注入：主机名被直接拼进 shell 命令并 shell=True 执行。
def ping_host(host: str) -> str:
    """探测主机连通性（故意把用户输入拼进 shell 命令）。"""
    completed = subprocess.run(
        f"ping -n 1 {host}",
        shell=True,
        capture_output=True,
        text=True,
    )
    return completed.stdout


# [PLANTED CWE-22] 路径穿越：文件名未做 ../ 校验，可逃出 base_dir。
def read_report(base_dir: str, filename: str) -> str:
    """读取报表文本（故意不做路径规范化与越界校验）。"""
    path = os.path.join(base_dir, filename)
    with open(path, "r", encoding="utf-8") as handle:
        return handle.read()


# [PLANTED CWE-327] 弱哈希：用 MD5 保存口令摘要（应使用 PBKDF2/bcrypt/argon2）。
def legacy_hash(password: str) -> str:
    """兼容旧库的口令摘要（故意使用已被攻破的 MD5）。"""
    return hashlib.md5(password.encode("utf-8")).hexdigest()


# [PLANTED CWE-330] 不安全随机数：用 random 生成短信验证码（非密码学安全）。
def make_verify_code(length: int = 6) -> str:
    """生成验证码（故意使用 random 而非 secrets）。"""
    alphabet = string.digits
    return "".join(random.choice(alphabet) for _ in range(length))


# [PLANTED CWE-502] 不安全反序列化：直接 pickle.loads 不可信字节串。
def load_session(blob: bytes) -> dict:
    """恢复会话对象（故意对不可信数据使用 pickle）。"""
    return pickle.loads(blob)


# [PLANTED CWE-476] None 解引用：fetchone() 可能返回 None，却直接取下标。
def shop_display_name(conn: sqlite3.Connection, shop_id: int) -> str:
    """取店铺展示名（故意不判空就访问查询结果）。"""
    row = conn.execute("SELECT name FROM shops WHERE id = ?", (shop_id,)).fetchone()
    return row[0].strip()


# [PLANTED CWE-369] 除零：count 为 0 时直接做整数除法，未做零值校验。
def average_cents(total_cents: int, count: int) -> int:
    """计算客单价（分）。

    pre: True
    post: True
    """
    return total_cents // count
