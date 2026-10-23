"""Users, one-time invite codes and login sessions."""
from __future__ import annotations

import base64
import hashlib
import hmac
import re
import secrets
import sqlite3
import time
import unicodedata
from dataclasses import dataclass
from typing import List, Optional

from .config import get_settings
from .db import transaction

USERNAME_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{2,31}$")
MIN_PASSWORD = 10
MAX_PASSWORD = 256

_SCRYPT_N, _SCRYPT_R, _SCRYPT_P = 2**15, 8, 1
_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"  # no 0/O, 1/I


class AccountError(Exception):
    """User-facing error (message shown in the UI)."""


@dataclass
class User:
    id: int
    username: str
    tier: str
    is_active: bool
    created_at: int


def _row_to_user(row: sqlite3.Row) -> User:
    return User(id=row["id"], username=row["username"], tier=row["tier"], is_active=bool(row["is_active"]),
                created_at=row["created_at"])


# ----------------------------------------------------------------------------- passwords
_PBKDF2_ITERATIONS = 600_000
_HAS_SCRYPT = hasattr(hashlib, "scrypt")  # missing when Python is built against LibreSSL


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    if _HAS_SCRYPT:
        digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=_SCRYPT_N, r=_SCRYPT_R, p=_SCRYPT_P,
                                maxmem=128 * 1024 * 1024, dklen=32)
        params = f"scrypt${_SCRYPT_N}${_SCRYPT_R}${_SCRYPT_P}"
    else:
        digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, _PBKDF2_ITERATIONS)
        params = f"pbkdf2_sha256${_PBKDF2_ITERATIONS}"
    return f"{params}${base64.b64encode(salt).decode()}${base64.b64encode(digest).decode()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        parts = stored.split("$")
        if parts[0] == "scrypt" and len(parts) == 6 and _HAS_SCRYPT:
            _, n, r, p, salt_b64, digest_b64 = parts
            expected = base64.b64decode(digest_b64)
            digest = hashlib.scrypt(password.encode("utf-8"), salt=base64.b64decode(salt_b64), n=int(n), r=int(r),
                                    p=int(p), maxmem=128 * 1024 * 1024, dklen=len(expected))
        elif parts[0] == "pbkdf2_sha256" and len(parts) == 4:
            _, iterations, salt_b64, digest_b64 = parts
            expected = base64.b64decode(digest_b64)
            digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), base64.b64decode(salt_b64), int(iterations))
        else:
            return False
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(digest, expected)


# Burn comparable CPU when the user does not exist, so timing does not reveal usernames.
_DUMMY_HASH = None


def _dummy_hash() -> str:
    global _DUMMY_HASH
    if _DUMMY_HASH is None:
        _DUMMY_HASH = hash_password(secrets.token_hex(8))
    return _DUMMY_HASH


def normalize_username(username: str) -> str:
    return unicodedata.normalize("NFKC", username or "").strip().lower()


def validate_new_password(password: str, password2: str) -> None:
    if password != password2:
        raise AccountError("Parolalar birbiriyle eşleşmiyor.")
    if len(password) < MIN_PASSWORD:
        raise AccountError(f"Parola en az {MIN_PASSWORD} karakter olmalıdır.")
    if len(password) > MAX_PASSWORD:
        raise AccountError("Parola çok uzun.")


# ----------------------------------------------------------------------------- invite codes
def normalize_code(code: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (code or "").upper())


def _code_hash(code: str) -> str:
    key = get_settings().secret_key.encode()
    return hmac.new(key, normalize_code(code).encode(), hashlib.sha256).hexdigest()


def generate_code() -> str:
    raw = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(20))  # ~100 bits
    return "-".join(raw[i:i + 5] for i in range(0, 20, 5))


@dataclass
class Invite:
    id: int
    hint: str
    tier: str
    note: Optional[str]
    created_at: int
    expires_at: Optional[int]
    revoked_at: Optional[int]
    used_at: Optional[int]
    used_by: Optional[str]

    @property
    def status(self) -> str:
        if self.used_at:
            return "kullanıldı"
        if self.revoked_at:
            return "iptal"
        if self.expires_at and self.expires_at < time.time():
            return "süresi doldu"
        return "geçerli"


def create_invites(conn: sqlite3.Connection, tier: str, count: int = 1, expires_days: Optional[float] = None,
                   note: Optional[str] = None) -> List[str]:
    settings = get_settings()
    if tier not in settings.tiers:
        raise AccountError(f"Bilinmeyen izin türü: {tier!r}. Tanımlı olanlar: {', '.join(settings.tiers)}")
    now = int(time.time())
    expires = int(now + expires_days * 86400) if expires_days else None
    codes = []
    with transaction(conn):
        for _ in range(count):
            code = generate_code()
            conn.execute(
                "INSERT INTO invite_codes (code_hash, code_hint, tier, note, created_at, expires_at) VALUES (?,?,?,?,?,?)",
                (_code_hash(code), code[:5], tier, note, now, expires),
            )
            codes.append(code)
    return codes


def list_invites(conn: sqlite3.Connection, include_closed: bool = False) -> List[Invite]:
    rows = conn.execute(
        "SELECT i.*, u.username AS used_by_name FROM invite_codes i LEFT JOIN users u ON u.id = i.used_by ORDER BY i.id"
    ).fetchall()
    out = [
        Invite(id=r["id"], hint=r["code_hint"], tier=r["tier"], note=r["note"], created_at=r["created_at"],
               expires_at=r["expires_at"], revoked_at=r["revoked_at"], used_at=r["used_at"], used_by=r["used_by_name"])
        for r in rows
    ]
    return out if include_closed else [i for i in out if i.status == "geçerli"]


def revoke_invite(conn: sqlite3.Connection, invite_id: int) -> bool:
    cur = conn.execute(
        "UPDATE invite_codes SET revoked_at=? WHERE id=? AND used_at IS NULL AND revoked_at IS NULL",
        (int(time.time()), invite_id),
    )
    return cur.rowcount > 0


# ----------------------------------------------------------------------------- users
def register(conn: sqlite3.Connection, username: str, password: str, password2: str, invite_code: str) -> User:
    username = normalize_username(username)
    if not USERNAME_RE.match(username):
        raise AccountError("Kullanıcı adı 3-32 karakter olmalı; yalnızca a-z, 0-9, nokta, tire ve alt çizgi içerebilir.")
    validate_new_password(password, password2)
    if not normalize_code(invite_code):
        raise AccountError("Davet kodu zorunludur.")
    password_hash = hash_password(password)
    now = int(time.time())
    with transaction(conn):
        invite = conn.execute(
            "SELECT * FROM invite_codes WHERE code_hash=?", (_code_hash(invite_code),)
        ).fetchone()
        if (invite is None or invite["used_at"] or invite["revoked_at"]
                or (invite["expires_at"] and invite["expires_at"] < now)):
            raise AccountError("Davet kodu geçersiz, süresi dolmuş ya da daha önce kullanılmış.")
        if conn.execute("SELECT 1 FROM users WHERE username=?", (username,)).fetchone():
            raise AccountError("Bu kullanıcı adı alınmış.")
        tier = invite["tier"] if invite["tier"] in get_settings().tiers else get_settings().default_tier
        cur = conn.execute(
            "INSERT INTO users (username, password_hash, tier, created_at) VALUES (?,?,?,?)",
            (username, password_hash, tier, now),
        )
        user_id = cur.lastrowid
        # Single use: the conditional update guarantees only one registration can consume it.
        claimed = conn.execute(
            "UPDATE invite_codes SET used_at=?, used_by=? WHERE id=? AND used_at IS NULL", (now, user_id, invite["id"])
        )
        if claimed.rowcount != 1:
            raise AccountError("Davet kodu daha önce kullanılmış.")
    return User(id=user_id, username=username, tier=tier, is_active=True, created_at=now)


def authenticate(conn: sqlite3.Connection, username: str, password: str) -> Optional[User]:
    row = conn.execute("SELECT * FROM users WHERE username=?", (normalize_username(username),)).fetchone()
    if row is None:
        verify_password(password, _dummy_hash())
        return None
    if not verify_password(password, row["password_hash"]) or not row["is_active"]:
        return None
    conn.execute("UPDATE users SET last_login_at=? WHERE id=?", (int(time.time()), row["id"]))
    return _row_to_user(row)


def get_user(conn: sqlite3.Connection, user_id: int) -> Optional[User]:
    row = conn.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
    return _row_to_user(row) if row else None


def find_user(conn: sqlite3.Connection, username: str) -> Optional[User]:
    row = conn.execute("SELECT * FROM users WHERE username=?", (normalize_username(username),)).fetchone()
    return _row_to_user(row) if row else None


def list_users(conn: sqlite3.Connection) -> List[sqlite3.Row]:
    return conn.execute(
        "SELECT u.*, (SELECT COUNT(*) FROM conversions c WHERE c.user_id=u.id AND c.ok=1) AS conversions "
        "FROM users u ORDER BY u.id"
    ).fetchall()


def set_tier(conn: sqlite3.Connection, username: str, tier: str) -> bool:
    if tier not in get_settings().tiers:
        raise AccountError(f"Bilinmeyen izin türü: {tier!r}")
    return conn.execute("UPDATE users SET tier=? WHERE username=?", (tier, normalize_username(username))).rowcount > 0


def set_active(conn: sqlite3.Connection, username: str, active: bool) -> bool:
    with transaction(conn):
        row = conn.execute("SELECT id FROM users WHERE username=?", (normalize_username(username),)).fetchone()
        if row is None:
            return False
        conn.execute("UPDATE users SET is_active=? WHERE id=?", (1 if active else 0, row["id"]))
        if not active:
            conn.execute("DELETE FROM sessions WHERE user_id=?", (row["id"],))
    return True


def change_password(conn: sqlite3.Connection, user_id: int, new_password: str, keep_token_hash: Optional[str] = None) -> None:
    with transaction(conn):
        conn.execute("UPDATE users SET password_hash=? WHERE id=?", (hash_password(new_password), user_id))
        if keep_token_hash:
            conn.execute("DELETE FROM sessions WHERE user_id=? AND token_hash<>?", (user_id, keep_token_hash))
        else:
            conn.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))


# ----------------------------------------------------------------------------- sessions
def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def create_session(conn: sqlite3.Connection, user_id: int) -> str:
    token = secrets.token_urlsafe(32)
    now = int(time.time())
    expires = now + get_settings().session_days * 86400
    conn.execute("INSERT INTO sessions (token_hash, user_id, created_at, expires_at) VALUES (?,?,?,?)",
                 (token_hash(token), user_id, now, expires))
    if secrets.randbelow(50) == 0:
        conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
    return token


def session_user(conn: sqlite3.Connection, token: Optional[str]) -> Optional[User]:
    if not token or len(token) > 128:
        return None
    row = conn.execute(
        "SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id WHERE s.token_hash=? AND s.expires_at>=?",
        (token_hash(token), int(time.time())),
    ).fetchone()
    if row is None or not row["is_active"]:
        return None
    return _row_to_user(row)


def delete_session(conn: sqlite3.Connection, token: Optional[str]) -> None:
    if token:
        conn.execute("DELETE FROM sessions WHERE token_hash=?", (token_hash(token),))
