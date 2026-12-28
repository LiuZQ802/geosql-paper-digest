"""Server-side studio accounts. Each request opens its own SQLite connection."""
import hashlib
import os
import re
import secrets
import sqlite3
import time
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path

from werkzeug.security import check_password_hash, generate_password_hash

ROLES = ("admin", "editor", "viewer")
SESSION_SECONDS = 12 * 3600
REMEMBER_SECONDS = 30 * 24 * 3600
LOCK_SECONDS = 15 * 60
USER_LIMIT = 5
IP_LIMIT = 25
USERNAME = re.compile(r"[a-zA-Z0-9_.-]{3,32}")
TOKEN = re.compile(r"[a-zA-Z0-9_-]{43}")


class AccountError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.message = message
        self.status = status


def _digest(value):
    return hashlib.sha256(value.encode("utf-8")).digest()


def _password_input(value):
    if isinstance(value, str) and 12 <= len(value) <= 128 and value.isprintable():
        return value
    return ""


def _password_hash(value):
    if not _password_input(value) or len(set(value.strip())) < 2:
        raise AccountError("密码须为 12 至 128 个可打印字符，不能只有空白或重复的同一字符。")
    return generate_password_hash(value, method="scrypt")


@lru_cache(maxsize=1)
def _dummy_hash():
    return generate_password_hash(secrets.token_urlsafe(32), method="scrypt")


def _timestamp():
    return datetime.fromtimestamp(time.time(), timezone.utc).isoformat(timespec="seconds")


def _public(row):
    return {"id": row["id"], "username": row["username"], "role": row["role"],
            "active": bool(row["active"]), "createdAt": row["created_at"],
            "lastLogin": row["last_login"], "mustChange": bool(row["must_change"])}


def _lookup(db, uid):
    if type(uid) is int and 0 < uid < 2**63:
        return db.execute("SELECT * FROM accounts WHERE id=?", (uid,)).fetchone()
    return None


def _admin(db, uid):
    actor = _lookup(db, uid)
    if not actor or not actor["active"] or actor["role"] != "admin":
        raise AccountError("此操作需要管理员权限。", 403)


def _insert(db, name, password, role):
    if not isinstance(name, str) or not USERNAME.fullmatch(name):
        raise AccountError("用户名须为 3 至 32 位英文字母、数字、点、短横线或下划线。")
    if role not in ROLES:
        raise AccountError("无效的账号角色。")
    try:
        result = db.execute("INSERT INTO accounts(username,password_hash,role,created_at) VALUES(?,?,?,?)",
                            (name, _password_hash(password), role, _timestamp()))
    except sqlite3.IntegrityError:
        raise AccountError("用户名已存在。", 409) from None
    return _public(_lookup(db, result.lastrowid))


def _revoke(db, row):
    db.execute("DELETE FROM sessions WHERE user_id=?", (row["id"],))
    db.execute("DELETE FROM login_limits WHERE bucket=?", (_digest("user:" + row["username"].lower()),))


class Accounts:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            os.close(os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        except FileExistsError:
            pass
        with closing(sqlite3.connect(self.path, timeout=15)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS accounts(
                    id INTEGER PRIMARY KEY,
                    username TEXT NOT NULL COLLATE NOCASE UNIQUE,
                    password_hash TEXT NOT NULL,
                    role TEXT NOT NULL CHECK(role IN ('admin','editor','viewer')),
                    active INTEGER NOT NULL DEFAULT 1,
                    must_change INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL, last_login TEXT
                );
                CREATE TABLE IF NOT EXISTS sessions(
                    token_hash BLOB PRIMARY KEY, user_id INTEGER NOT NULL REFERENCES accounts(id),
                    expires_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS sessions_user ON sessions(user_id);
                CREATE INDEX IF NOT EXISTS sessions_expiry ON sessions(expires_at);
                CREATE TABLE IF NOT EXISTS login_limits(
                    bucket BLOB PRIMARY KEY, failed INTEGER NOT NULL, expires_at REAL NOT NULL
                );
                CREATE INDEX IF NOT EXISTS limits_expiry ON login_limits(expires_at);
            """)
        # Pay the dummy KDF initialization cost before any login, regardless of username.
        _dummy_hash()

    @contextmanager
    def _db(self, write=False):
        with closing(sqlite3.connect(self.path, timeout=15)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            with db:
                # Serialize writes across threads and workers. Authorization and updates are atomic.
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                yield db

    def bootstrap(self, username, password):
        with self._db(write=True) as db:
            if db.execute("SELECT 1 FROM accounts LIMIT 1").fetchone():
                return None
            return _insert(db, username, password, "admin")

    def login(self, username, password, ip, *, remember=False):
        name = username if isinstance(username, str) and USERNAME.fullmatch(username) else ""
        user_key = _digest("user:" + name.lower())
        ip_key = _digest("ip:" + str(ip or "unknown")[:128])
        with self._db(write=True) as db:
            now = time.time()
            db.execute("DELETE FROM login_limits WHERE expires_at<=?", (now,))
            for key, limit in ((user_key, USER_LIMIT), (ip_key, IP_LIMIT)):
                count = db.execute("SELECT failed FROM login_limits WHERE bucket=?", (key,)).fetchone()
                if count and count[0] >= limit:
                    raise AccountError("登录尝试过多，请在 15 分钟后重试。", 429)
            row = db.execute("SELECT * FROM accounts WHERE username=?", (name,)).fetchone()
            valid = check_password_hash(row["password_hash"] if row else _dummy_hash(), _password_input(password))
            if valid and row and row["active"]:
                token = secrets.token_urlsafe(32)
                db.execute("DELETE FROM login_limits WHERE bucket=?", (user_key,))
                db.execute("DELETE FROM sessions WHERE expires_at<=?", (now,))
                duration = REMEMBER_SECONDS if remember and not row["must_change"] else SESSION_SECONDS
                db.execute("INSERT INTO sessions VALUES(?,?,?)", (_digest(token), row["id"], now + duration))
                db.execute("UPDATE accounts SET last_login=? WHERE id=?", (_timestamp(), row["id"]))
                return token, _public(_lookup(db, row["id"]))
            db.executemany("""INSERT INTO login_limits VALUES(?,1,?)
                              ON CONFLICT(bucket) DO UPDATE SET failed=failed+1, expires_at=excluded.expires_at""",
                           [(key, now + LOCK_SECONDS) for key in (user_key, ip_key)])
        # Raise after the transaction commits, including for unknown and disabled users.
        raise AccountError("用户名或密码不正确。", 401)

    def resolve(self, token):
        if not isinstance(token, str) or not TOKEN.fullmatch(token):
            return None
        with self._db() as db:
            row = db.execute("""SELECT a.* FROM accounts a JOIN sessions s ON s.user_id=a.id
                                WHERE s.token_hash=? AND s.expires_at>? AND a.active=1""",
                             (_digest(token), time.time())).fetchone()
            return _public(row) if row else None

    def logout(self, token):
        if isinstance(token, str) and TOKEN.fullmatch(token):
            with self._db(write=True) as db:
                db.execute("DELETE FROM sessions WHERE token_hash=?", (_digest(token),))

    def users(self, actor_id):
        with self._db() as db:
            _admin(db, actor_id)
            return [_public(row) for row in db.execute("SELECT * FROM accounts ORDER BY id")]

    def create(self, actor_id, username, password, role):
        with self._db(write=True) as db:
            _admin(db, actor_id)
            return _insert(db, username, password, role)

    def update(self, actor_id, user_id, changes):
        with self._db(write=True) as db:
            _admin(db, actor_id)
            if not isinstance(changes, dict) or not changes or changes.keys() - {"role", "active", "password"}:
                raise AccountError("只能修改角色、启用状态或密码。")
            row = _lookup(db, user_id)
            if not row:
                raise AccountError("找不到此账号。", 404)
            role = changes.get("role", row["role"])
            active = changes.get("active", bool(row["active"]))
            if role not in ROLES or type(active) is not bool:
                raise AccountError("角色或启用状态无效。")
            if row["active"] and row["role"] == "admin" and (not active or role != "admin"):
                if user_id == actor_id:
                    raise AccountError("不能停用自己或降低自己的管理员权限。", 409)
                if not db.execute("SELECT 1 FROM accounts WHERE active=1 AND role='admin' AND id<>?",
                                  (user_id,)).fetchone():
                    raise AccountError("必须保留至少一名可用的管理员。", 409)
            if "password" in changes:
                if user_id == actor_id:
                    raise AccountError("请使用修改本人密码功能。")
                db.execute("UPDATE accounts SET password_hash=?, must_change=1 WHERE id=?",
                           (_password_hash(changes["password"]), user_id))
            if "password" in changes or role != row["role"] or active != row["active"]:
                db.execute("UPDATE accounts SET role=?, active=? WHERE id=?", (role, active, user_id))
                _revoke(db, row)
            return _public(_lookup(db, user_id))

    def change_password(self, actor_id, current, password):
        with self._db(write=True) as db:
            row = _lookup(db, actor_id)
            if not row or not row["active"]:
                raise AccountError("账号不可用，请重新登录。", 403)
            if not check_password_hash(row["password_hash"], _password_input(current)):
                raise AccountError("当前密码不正确。")
            if current == password:
                raise AccountError("新密码须与当前密码不同。")
            db.execute("UPDATE accounts SET password_hash=?, must_change=0 WHERE id=?",
                       (_password_hash(password), actor_id))
            _revoke(db, row)
            return _public(_lookup(db, actor_id))

    def reset_admin(self, username, password):
        """For the local recovery CLI only. Never promote a non-administrator."""
        with self._db(write=True) as db:
            row = db.execute("SELECT * FROM accounts WHERE username=? AND role='admin'", (username,)).fetchone()
            if not row:
                raise AccountError("找不到此管理员账号。", 404)
            db.execute("UPDATE accounts SET password_hash=?, active=1, must_change=1 WHERE id=?",
                       (_password_hash(password), row["id"]))
            _revoke(db, row)
            return _public(_lookup(db, row["id"]))
