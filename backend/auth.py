# -*- coding: utf-8 -*-
from __future__ import annotations

import secrets

from db import connect, ensure_db

_SESSIONS: dict[str, dict] = {}
DEFAULT_PASS = "admin123"


def ensure_users() -> None:
    ensure_db()
    # 幂等补齐内置账号：全新库一次插入三个；复用旧数据卷（只有 admin/observer）
    # 时也会补建第二 mapper 账号 clerk，支撑「双岗同戳」争用复核。
    # INSERT OR IGNORE 不覆盖已存在账号的密码与角色。
    accounts = [
        ("admin", DEFAULT_PASS, "mapper"),
        ("clerk", DEFAULT_PASS, "mapper"),
        ("observer", DEFAULT_PASS, "observer"),
    ]
    with connect() as conn:
        for username, password, role in accounts:
            conn.execute(
                "INSERT OR IGNORE INTO users(username, password, role) VALUES (?,?,?)",
                (username, password, role),
            )


def login(username: str, password: str) -> str | None:
    with connect() as conn:
        row = conn.execute(
            "SELECT username, role, password FROM users WHERE username=?",
            (username,),
        ).fetchone()
    if not row or row["password"] != password:
        return None
    token = secrets.token_hex(16)
    _SESSIONS[token] = {"username": row["username"], "role": row["role"]}
    return token


def user_of(token: str | None) -> dict | None:
    if not token:
        return None
    return _SESSIONS.get(token)
