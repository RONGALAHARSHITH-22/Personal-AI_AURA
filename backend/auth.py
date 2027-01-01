"""Local-only offline authentication using Python stdlib PBKDF2-HMAC-SHA256 and hashed server-side sessions."""

import hashlib
import hmac
import secrets
import threading
import time
from typing import Any, Dict, Optional

from db import get_all_settings, get_conn, record_audit, update_settings

KDF_ITERATIONS = 200_000
SESSION_TTL_SECONDS = 24 * 3600
MAX_FAILED_ATTEMPTS = 5
LOCKOUT_SECONDS = 60

_LOCK = threading.RLock()
_FAILED_ATTEMPTS: Dict[str, list] = {}
_LOCKED_UNTIL: Dict[str, float] = {}


def _hash_password(password: str, salt_hex: str, iterations: int = KDF_ITERATIONS) -> str:
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(iterations))
    return dk.hex()


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def _public_user(row: Any) -> Dict[str, Any]:
    return {
        "id": int(row["id"]),
        "username": str(row["username"]),
        "created_at": row["created_at"],
        "last_login_at": row["last_login_at"],
    }


def user_count() -> int:
    with _LOCK:
        row = get_conn().execute("SELECT COUNT(*) AS c FROM users").fetchone()
    return int(row["c"]) if row else 0


def is_auth_enabled() -> bool:
    return bool(get_all_settings().get("auth_enabled", False)) and user_count() > 0


def get_auth_status(raw_token: Optional[str] = None) -> Dict[str, Any]:
    count = user_count()
    enabled = is_auth_enabled()
    user = validate_session(raw_token) if (enabled and raw_token) else None
    return {
        "auth_enabled": enabled,
        "setup_required": count == 0,
        "authenticated": bool(user) if enabled else True,
        "user": user,
    }


def _check_lockout(key: str) -> None:
    now = time.monotonic()
    with _LOCK:
        until = _LOCKED_UNTIL.get(key, 0.0)
        if until > now:
            remaining = int(until - now) + 1
            raise PermissionError(f"Too many failed attempts. Try again in {remaining}s.")
        if until:
            _LOCKED_UNTIL.pop(key, None)


def _record_failure(key: str) -> None:
    now = time.monotonic()
    with _LOCK:
        hits = [t for t in _FAILED_ATTEMPTS.get(key, []) if (now - t) < LOCKOUT_SECONDS]
        hits.append(now)
        _FAILED_ATTEMPTS[key] = hits
        if len(hits) >= MAX_FAILED_ATTEMPTS:
            _LOCKED_UNTIL[key] = now + LOCKOUT_SECONDS
            _FAILED_ATTEMPTS[key] = []


def _clear_failures(key: str) -> None:
    with _LOCK:
        _FAILED_ATTEMPTS.pop(key, None)
        _LOCKED_UNTIL.pop(key, None)


def reset_lockouts() -> None:
    with _LOCK:
        _FAILED_ATTEMPTS.clear()
        _LOCKED_UNTIL.clear()


def create_user(username: str, password: str, *, setup_only: bool = False) -> Dict[str, Any]:
    uname = (username or "").strip()
    if len(uname) < 3 or len(uname) > 48:
        raise ValueError("Username must be between 3 and 48 characters.")
    if len(password or "") < 8:
        raise ValueError("Password must be at least 8 characters.")
    with _LOCK:
        if setup_only and user_count() > 0:
            raise PermissionError("Initial setup already completed.")
        conn = get_conn()
        exists = conn.execute("SELECT id FROM users WHERE lower(username) = lower(?)", (uname,)).fetchone()
        if exists:
            raise ValueError("Username already exists.")
        salt_hex = secrets.token_hex(16)
        pw_hash = _hash_password(password, salt_hex, KDF_ITERATIONS)
        cur = conn.execute(
            "INSERT INTO users (username, password_hash, salt, kdf_iterations) VALUES (?, ?, ?, ?)",
            (uname, pw_hash, salt_hex, KDF_ITERATIONS),
        )
        conn.commit()
        user_id = int(cur.lastrowid)
        row = conn.execute("SELECT * FROM users WHERE id = ?", (user_id,)).fetchone()
    update_settings({"auth_enabled": True})
    record_audit("auth_setup", "CONTROL", {"username": uname}, True, "created", {"user_id": user_id})
    return _public_user(row)


def verify_user(username: str, password: str) -> Optional[Dict[str, Any]]:
    uname = (username or "").strip()
    lock_key = uname.lower() or "_empty"
    _check_lockout(lock_key)
    with _LOCK:
        conn = get_conn()
        row = conn.execute("SELECT * FROM users WHERE lower(username) = lower(?)", (uname,)).fetchone()
        if not row:
            # Constant-effort dummy hash to limit user-enumeration timing signals
            _hash_password(password or "", "00" * 16, KDF_ITERATIONS)
            _record_failure(lock_key)
            record_audit("auth_login", "READ", {"username": uname}, False, "failed", {"reason": "invalid_credentials"})
            return None
        expected = str(row["password_hash"])
        actual = _hash_password(password or "", str(row["salt"]), int(row["kdf_iterations"] or KDF_ITERATIONS))
        if not hmac.compare_digest(expected, actual):
            _record_failure(lock_key)
            record_audit("auth_login", "READ", {"username": uname}, False, "failed", {"reason": "invalid_credentials"})
            return None
        conn.execute("UPDATE users SET last_login_at = CURRENT_TIMESTAMP WHERE id = ?", (int(row["id"]),))
        conn.commit()
        updated = conn.execute("SELECT * FROM users WHERE id = ?", (int(row["id"]),)).fetchone()
    _clear_failures(lock_key)
    record_audit("auth_login", "READ", {"username": uname}, True, "ok", {"user_id": int(updated["id"])})
    return _public_user(updated)


def change_password(user_id: int, current_password: str, new_password: str) -> bool:
    if len(new_password or "") < 8:
        raise ValueError("New password must be at least 8 characters.")
    with _LOCK:
        conn = get_conn()
        row = conn.execute("SELECT * FROM users WHERE id = ?", (int(user_id),)).fetchone()
        if not row:
            raise ValueError("User not found.")
        expected = str(row["password_hash"])
        actual = _hash_password(current_password or "", str(row["salt"]), int(row["kdf_iterations"] or KDF_ITERATIONS))
        if not hmac.compare_digest(expected, actual):
            raise PermissionError("Current password is incorrect.")
        salt_hex = secrets.token_hex(16)
        new_hash = _hash_password(new_password, salt_hex, KDF_ITERATIONS)
        conn.execute(
            "UPDATE users SET password_hash = ?, salt = ?, kdf_iterations = ? WHERE id = ?",
            (new_hash, salt_hex, KDF_ITERATIONS, int(user_id)),
        )
        # Invalidate old sessions after password change
        conn.execute("DELETE FROM auth_sessions WHERE user_id = ?", (int(user_id),))
        conn.commit()
    record_audit("auth_change_password", "CONTROL", {"user_id": int(user_id)}, True, "ok", {})
    return True


def create_session(user_id: int, ttl_seconds: int = SESSION_TTL_SECONDS) -> Dict[str, Any]:
    raw_token = secrets.token_urlsafe(32)
    t_hash = _hash_token(raw_token)
    now = time.time()
    expires_at = now + ttl_seconds
    with _LOCK:
        conn = get_conn()
        conn.execute("DELETE FROM auth_sessions WHERE expires_at < ?", (now,))
        conn.execute(
            "INSERT INTO auth_sessions (token_hash, user_id, created_at, expires_at) VALUES (?, ?, ?, ?)",
            (t_hash, int(user_id), now, expires_at),
        )
        conn.commit()
    return {"token": raw_token, "expires_at": expires_at}


def validate_session(raw_token: Optional[str]) -> Optional[Dict[str, Any]]:
    if not raw_token:
        return None
    t_hash = _hash_token(raw_token.strip())
    now = time.time()
    with _LOCK:
        conn = get_conn()
        row = conn.execute(
            """
            SELECT u.id, u.username, u.created_at, u.last_login_at, s.expires_at
            FROM auth_sessions s
            JOIN users u ON u.id = s.user_id
            WHERE s.token_hash = ?
            """,
            (t_hash,),
        ).fetchone()
        if not row:
            return None
        if float(row["expires_at"]) < now:
            conn.execute("DELETE FROM auth_sessions WHERE token_hash = ?", (t_hash,))
            conn.commit()
            return None
    return _public_user(row)


def revoke_session(raw_token: Optional[str]) -> bool:
    if not raw_token:
        return False
    t_hash = _hash_token(raw_token.strip())
    with _LOCK:
        conn = get_conn()
        cur = conn.execute("DELETE FROM auth_sessions WHERE token_hash = ?", (t_hash,))
        conn.commit()
        return cur.rowcount > 0
