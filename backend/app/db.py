"""SQLite 持久层：会话记录、用户画像、用量账单、生成的行程。

为什么用 SQLite 而不是 PostgreSQL：答辩现场不用装数据库服务，零配置即可跑通；
表结构和 SQL 都是标准的，需要时可以平滑迁到 PostgreSQL（见 README「数据库迁移」）。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
import threading
import time
import uuid
from contextlib import closing
from typing import Any

from .config import settings

_lock = threading.Lock()
_READY = False

SCHEMA = """
CREATE TABLE IF NOT EXISTS threads (
    thread_id   TEXT PRIMARY KEY,
    user_id     TEXT NOT NULL,
    title       TEXT,
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS messages (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id   TEXT NOT NULL,
    user_id     TEXT NOT NULL,
    role        TEXT NOT NULL,
    content     TEXT NOT NULL,
    mode        TEXT,
    created_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_msg_thread ON messages(thread_id, id);

CREATE TABLE IF NOT EXISTS profiles (
    user_id     TEXT NOT NULL,
    key         TEXT NOT NULL,
    value       TEXT NOT NULL,
    source      TEXT,
    updated_at  REAL NOT NULL,
    PRIMARY KEY (user_id, key)
);

CREATE TABLE IF NOT EXISTS usage_log (
    id                INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id           TEXT NOT NULL,
    model             TEXT,
    mode              TEXT,
    prompt_tokens     INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    cost              REAL NOT NULL DEFAULT 0,
    created_at        REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_usage_time ON usage_log(user_id, created_at);

CREATE TABLE IF NOT EXISTS plans (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    thread_id   TEXT,
    user_id     TEXT NOT NULL,
    city        TEXT,
    days        INTEGER,
    plan_json   TEXT NOT NULL,
    created_at  REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS users (
    user_id       TEXT PRIMARY KEY,
    username      TEXT NOT NULL UNIQUE COLLATE NOCASE,
    password_hash TEXT NOT NULL,
    salt          TEXT NOT NULL,
    role          TEXT NOT NULL DEFAULT 'user',
    created_at    REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS auth_tokens (
    token       TEXT PRIMARY KEY,
    user_id     TEXT NOT NULL,
    created_at  REAL NOT NULL,
    expires_at  REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_auth_user ON auth_tokens(user_id);
"""


def _connect() -> sqlite3.Connection:
    global _READY
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(settings.db_path, timeout=15)
    conn.row_factory = sqlite3.Row
    if not _READY:  # 首次连接自动建表，脚本/单测直接调用也不需要额外初始化
        conn.executescript(SCHEMA)
        conn.commit()
        _READY = True
    return conn


def init_db() -> None:
    with _lock, closing(_connect()) as conn:
        conn.executescript(SCHEMA)
        conn.commit()
    ensure_default_admin()


# ---------------------------------------------------------------- 用户与会话
def _hash_password(password: str, salt: str) -> str:
    return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 120_000).hex()


def create_user(username: str, password: str, role: str = "user") -> dict:
    username = username.strip()
    if not (3 <= len(username) <= 20) or not all(c.isalnum() or c in "_-" for c in username):
        raise ValueError("用户名需为 3-20 位字母、数字、下划线或连字符")
    if len(password) < 6 or len(password) > 100:
        raise ValueError("密码长度需为 6-100 位")
    salt = secrets.token_hex(16)
    user_id = ("admin-" if role == "admin" else "u-") + uuid.uuid4().hex[:16]
    now = time.time()
    with _lock, closing(_connect()) as conn:
        try:
            conn.execute(
                """INSERT INTO users(user_id,username,password_hash,salt,role,created_at)
                   VALUES(?,?,?,?,?,?)""",
                (user_id, username, _hash_password(password, salt), salt, role, now),
            )
            conn.commit()
        except sqlite3.IntegrityError as exc:
            raise ValueError("用户名已存在") from exc
    return {"user_id": user_id, "username": username, "role": role}


def ensure_default_admin() -> None:
    with closing(_connect()) as conn:
        row = conn.execute("SELECT 1 FROM users WHERE role='admin' LIMIT 1").fetchone()
    if row:
        return
    try:
        create_user(settings.admin_username, settings.admin_password, role="admin")
    except ValueError:
        # 并发启动或同名普通用户已存在时不阻塞启动；管理员可由数据库另行提升。
        pass


def verify_user(username: str, password: str) -> dict | None:
    with closing(_connect()) as conn:
        row = conn.execute(
            "SELECT user_id,username,password_hash,salt,role FROM users WHERE username=?",
            (username.strip(),),
        ).fetchone()
    if not row:
        return None
    expected = row["password_hash"]
    actual = _hash_password(password, row["salt"])
    if not hmac.compare_digest(expected, actual):
        return None
    return {"user_id": row["user_id"], "username": row["username"], "role": row["role"]}


def create_auth_token(user_id: str, ttl_seconds: int = 7 * 24 * 3600) -> str:
    token = secrets.token_urlsafe(32)
    now = time.time()
    with _lock, closing(_connect()) as conn:
        conn.execute(
            "INSERT INTO auth_tokens(token,user_id,created_at,expires_at) VALUES(?,?,?,?)",
            (token, user_id, now, now + ttl_seconds),
        )
        conn.commit()
    return token


def get_user_by_token(token: str) -> dict | None:
    if not token:
        return None
    now = time.time()
    with closing(_connect()) as conn:
        row = conn.execute(
            """SELECT u.user_id, u.username, u.role, t.expires_at
               FROM auth_tokens t JOIN users u ON u.user_id=t.user_id
               WHERE t.token=?""",
            (token,),
        ).fetchone()
    if not row or row["expires_at"] < now:
        return None
    return {"user_id": row["user_id"], "username": row["username"], "role": row["role"]}


def delete_auth_token(token: str) -> None:
    if not token:
        return
    with _lock, closing(_connect()) as conn:
        conn.execute("DELETE FROM auth_tokens WHERE token=?", (token,))
        conn.commit()


# ---------------------------------------------------------------- 会话与消息
def touch_thread(thread_id: str, user_id: str, title: str | None = None) -> None:
    now = time.time()
    with _lock, closing(_connect()) as conn:
        conn.execute(
            """INSERT INTO threads(thread_id, user_id, title, created_at, updated_at)
                   VALUES(?,?,?,?,?)
               ON CONFLICT(thread_id) DO UPDATE SET updated_at=excluded.updated_at""",
            (thread_id, user_id, title, now, now),
        )
        conn.commit()


def add_message(
    thread_id: str, user_id: str, role: str, content: str, mode: str | None = None
) -> None:
    now = time.time()
    with _lock, closing(_connect()) as conn:
        conn.execute(
            "INSERT INTO messages(thread_id,user_id,role,content,mode,created_at) VALUES(?,?,?,?,?,?)",
            (thread_id, user_id, role, content, mode, now),
        )
        # 首条用户消息作为会话标题，方便在"历史会话"下拉里辨认；已有标题不覆盖
        if role == "user":
            title = " ".join(str(content).split())[:24]
            conn.execute(
                "UPDATE threads SET title=? WHERE thread_id=? AND (title IS NULL OR title='')",
                (title, thread_id),
            )
        conn.commit()
    touch_thread(thread_id, user_id)


def get_messages(thread_id: str, limit: int = 20, user_id: str | None = None) -> list[dict]:
    sql = "SELECT role, content, mode, created_at FROM messages WHERE thread_id=?"
    args: list[Any] = [thread_id]
    if user_id:
        sql += " AND user_id=?"
        args.append(user_id)
    sql += " ORDER BY id DESC LIMIT ?"
    args.append(limit)
    with closing(_connect()) as conn:
        rows = conn.execute(sql, args).fetchall()
    return [dict(r) for r in reversed(rows)]


def list_threads(user_id: str, limit: int = 20) -> list[dict]:
    with closing(_connect()) as conn:
        rows = conn.execute(
            "SELECT thread_id, user_id, title, updated_at FROM threads WHERE user_id=? ORDER BY updated_at DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def get_thread_owner(thread_id: str) -> str | None:
    with closing(_connect()) as conn:
        row = conn.execute(
            "SELECT user_id FROM threads WHERE thread_id=?", (thread_id,)
        ).fetchone()
    return row["user_id"] if row else None


def list_all_threads(limit: int = 100) -> list[dict]:
    with closing(_connect()) as conn:
        rows = conn.execute(
            """SELECT t.thread_id, t.title, t.user_id, t.updated_at, u.username
               FROM threads t LEFT JOIN users u ON u.user_id=t.user_id
               ORDER BY t.updated_at DESC LIMIT ?""",
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


# ---------------------------------------------------------------- 长记忆：用户画像
def upsert_profile(user_id: str, key: str, value: str, source: str = "auto") -> None:
    value = str(value).strip()
    if not key or not value:
        return
    with _lock, closing(_connect()) as conn:
        conn.execute(
            """INSERT INTO profiles(user_id,key,value,source,updated_at) VALUES(?,?,?,?,?)
               ON CONFLICT(user_id,key) DO UPDATE SET
                   value=excluded.value, source=excluded.source, updated_at=excluded.updated_at""",
            (user_id, key.strip(), value, source, time.time()),
        )
        conn.commit()


def get_profiles(user_id: str) -> dict[str, str]:
    with closing(_connect()) as conn:
        rows = conn.execute(
            "SELECT key, value FROM profiles WHERE user_id=? ORDER BY updated_at DESC",
            (user_id,),
        ).fetchall()
    return {r["key"]: r["value"] for r in rows}


def delete_profile(user_id: str, key: str) -> None:
    with _lock, closing(_connect()) as conn:
        conn.execute("DELETE FROM profiles WHERE user_id=? AND key=?", (user_id, key))
        conn.commit()


# ---------------------------------------------------------------- 用量账单
def log_usage(
    user_id: str,
    model: str,
    mode: str,
    prompt_tokens: int,
    completion_tokens: int,
    cost: float,
) -> None:
    with _lock, closing(_connect()) as conn:
        conn.execute(
            """INSERT INTO usage_log(user_id,model,mode,prompt_tokens,completion_tokens,cost,created_at)
               VALUES(?,?,?,?,?,?,?)""",
            (user_id, model, mode, prompt_tokens, completion_tokens, cost, time.time()),
        )
        conn.commit()


def usage_summary(user_id: str | None = None) -> dict:
    day_start = time.time() - 24 * 3600
    with closing(_connect()) as conn:
        if user_id is None:
            row = conn.execute(
                """SELECT COUNT(*) AS calls,
                          COALESCE(SUM(prompt_tokens),0) AS pt,
                          COALESCE(SUM(completion_tokens),0) AS ct,
                          COALESCE(SUM(cost),0) AS cost,
                          COALESCE(MAX(created_at),0) AS last_at
                   FROM usage_log WHERE created_at>=?""",
                (day_start,),
            ).fetchone()
        else:
            row = conn.execute(
                """SELECT COUNT(*) AS calls,
                          COALESCE(SUM(prompt_tokens),0) AS pt,
                          COALESCE(SUM(completion_tokens),0) AS ct,
                          COALESCE(SUM(cost),0) AS cost,
                          COALESCE(MAX(created_at),0) AS last_at
                   FROM usage_log WHERE user_id=? AND created_at>=?""",
                (user_id, day_start),
            ).fetchone()
    return {
        "calls_24h": row["calls"],
        "prompt_tokens_24h": row["pt"],
        "completion_tokens_24h": row["ct"],
        "cost_24h": round(row["cost"], 6),
        "last_call_at": row["last_at"],
    }


def today_tokens(user_id: str) -> int:
    day_start = time.time() - 24 * 3600
    with closing(_connect()) as conn:
        row = conn.execute(
            """SELECT COALESCE(SUM(prompt_tokens+completion_tokens),0) AS t
               FROM usage_log WHERE user_id=? AND created_at>=?""",
            (user_id, day_start),
        ).fetchone()
    return int(row["t"])


# ---------------------------------------------------------------- 行程存档
def save_plan(thread_id: str, user_id: str, plan: dict) -> None:
    with _lock, closing(_connect()) as conn:
        conn.execute(
            "INSERT INTO plans(thread_id,user_id,city,days,plan_json,created_at) VALUES(?,?,?,?,?,?)",
            (
                thread_id,
                user_id,
                plan.get("city"),
                plan.get("days"),
                json.dumps(plan, ensure_ascii=False),
                time.time(),
            ),
        )
        conn.commit()


def list_plans(user_id: str, limit: int = 10) -> list[dict]:
    with closing(_connect()) as conn:
        rows = conn.execute(
            "SELECT id, thread_id, user_id, city, days, plan_json, created_at FROM plans WHERE user_id=? ORDER BY id DESC LIMIT ?",
            (user_id, limit),
        ).fetchall()
    out = []
    for r in rows:
        item = dict(r)
        item["plan"] = json.loads(item.pop("plan_json"))
        out.append(item)
    return out


def list_all_plans(limit: int = 20) -> list[dict]:
    with closing(_connect()) as conn:
        rows = conn.execute(
            """SELECT p.id, p.thread_id, p.user_id, p.city, p.days, p.plan_json, p.created_at,
                      u.username
               FROM plans p LEFT JOIN users u ON u.user_id=p.user_id
               ORDER BY p.id DESC LIMIT ?""",
            (limit,),
        ).fetchall()
    out = []
    for r in rows:
        item = dict(r)
        item["plan"] = json.loads(item.pop("plan_json"))
        out.append(item)
    return out