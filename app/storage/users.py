"""用户与会话。"""
from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta

from ..security import hash_password, new_token, token_digest, verify_password
from ..util import now_iso
from .db import Database

ROLES = ("admin", "user")
SESSION_HOURS = 72


class UserStore:
    def __init__(self, db: Database):
        self.db = db

    def count(self) -> int:
        with self.db.connect() as conn:
            return conn.execute("SELECT COUNT(*) FROM users").fetchone()[0]

    def create(self, username: str, password: str, role: str) -> None:
        if role not in ROLES:
            raise ValueError(f"未知角色：{role}")
        try:
            with self.db.connect() as conn:
                conn.execute(
                    "INSERT INTO users (username, password_hash, role, created_at) VALUES (?, ?, ?, ?)",
                    (username, hash_password(password), role, now_iso()),
                )
        except sqlite3.IntegrityError as exc:
            raise ValueError(f"用户已存在：{username}") from exc

    def get(self, username: str) -> dict | None:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT username, role, disabled, created_at FROM users WHERE username = ?", (username,)
            ).fetchone()
        return dict(row) if row else None

    def list(self) -> list[dict]:
        with self.db.connect() as conn:
            rows = conn.execute("SELECT username, role, disabled, created_at FROM users ORDER BY username").fetchall()
        return [dict(row) for row in rows]

    def update(self, username: str, *, password: str | None = None, role: str | None = None,
               disabled: bool | None = None) -> None:
        if role is not None and role not in ROLES:
            raise ValueError(f"未知角色：{role}")
        with self.db.transaction() as conn:
            if conn.execute("SELECT 1 FROM users WHERE username = ?", (username,)).fetchone() is None:
                raise KeyError(username)
            if password is not None:
                conn.execute("UPDATE users SET password_hash = ? WHERE username = ?", (hash_password(password), username))
                conn.execute("DELETE FROM sessions WHERE username = ?", (username,))
            if role is not None:
                conn.execute("UPDATE users SET role = ? WHERE username = ?", (role, username))
            if disabled is not None:
                conn.execute("UPDATE users SET disabled = ? WHERE username = ?", (int(disabled), username))
                if disabled:
                    conn.execute("DELETE FROM sessions WHERE username = ?", (username,))

    def authenticate(self, username: str, password: str) -> dict | None:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT username, role, password_hash FROM users WHERE username = ? AND disabled = 0", (username,)
            ).fetchone()
        if row is None or not verify_password(password, row["password_hash"]):
            return None
        return {"username": row["username"], "role": row["role"]}

    def create_session(self, username: str) -> tuple[str, str]:
        token = new_token()
        expires_at = (datetime.now(UTC) + timedelta(hours=SESSION_HOURS)).isoformat(timespec="seconds")
        with self.db.connect() as conn:
            conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now_iso(),))
            conn.execute(
                "INSERT INTO sessions (token_digest, username, expires_at) VALUES (?, ?, ?)",
                (token_digest(token), username, expires_at),
            )
        return token, expires_at

    def session_user(self, token: str) -> dict | None:
        if not token:
            return None
        with self.db.connect() as conn:
            row = conn.execute(
                """SELECT u.username, u.role FROM sessions s JOIN users u ON u.username = s.username
                   WHERE s.token_digest = ? AND s.expires_at > ? AND u.disabled = 0""",
                (token_digest(token), now_iso()),
            ).fetchone()
        return dict(row) if row else None

    def delete_session(self, token: str) -> None:
        with self.db.connect() as conn:
            conn.execute("DELETE FROM sessions WHERE token_digest = ?", (token_digest(token),))
