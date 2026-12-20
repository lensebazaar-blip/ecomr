"""Password hashing, opaque DB-backed session cookies, RBAC, and Drive ownership checks."""

from __future__ import annotations

import hashlib
import hmac
import os
import secrets
from datetime import datetime, timedelta, timezone
from pathlib import PurePosixPath
from urllib.parse import urlparse

from fastapi import HTTPException, Request, Response
from sqlalchemy.orm import Session

from .models import AuditLog, User, UserSession

SESSION_COOKIE_NAME = "ecomr_session"
SESSION_TTL_HOURS = 168  # 7 days
LOGIN_WINDOW_MINUTES = 15
MAX_FAILED_LOGINS = 10
SCRYPT_N = 16384
SCRYPT_R = 8
SCRYPT_P = 1


def hash_password(password: str) -> str:
    if len(password) < 8:
        raise ValueError("Password must be at least 8 characters.")
    salt = secrets.token_bytes(16)
    dk = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=32)
    return f"scrypt${salt.hex()}${dk.hex()}"


def verify_password(password: str, stored_hash: str) -> bool:
    if not stored_hash or not stored_hash.startswith("scrypt$"):
        return False
    parts = stored_hash.split("$")
    if len(parts) != 3:
        return False
    try:
        salt = bytes.fromhex(parts[1])
        expected = bytes.fromhex(parts[2])
    except ValueError:
        return False
    actual = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P, dklen=len(expected))
    return hmac.compare_digest(actual, expected)


def _hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def create_session(db: Session, user: User, *, ttl_hours: int = SESSION_TTL_HOURS) -> str:
    raw_token = secrets.token_urlsafe(32)
    now = datetime.now(timezone.utc)
    sess = UserSession(
        user_id=user.id,
        token_hash=_hash_token(raw_token),
        expires_at=now + timedelta(hours=ttl_hours),
    )
    db.add(sess)
    db.commit()
    return raw_token


def _extract_raw_token(request: Request) -> str:
    cookie_token = request.cookies.get(SESSION_COOKIE_NAME, "").strip()
    if cookie_token:
        return cookie_token
    auth_header = request.headers.get("authorization", "").strip()
    if auth_header.lower().startswith("bearer "):
        return auth_header[7:].strip()
    return ""


def get_current_user(db: Session, request: Request) -> User | None:
    raw_token = _extract_raw_token(request)
    if not raw_token:
        return None
    token_hash = _hash_token(raw_token)
    sess = db.query(UserSession).filter_by(token_hash=token_hash).first()
    if sess is None:
        return None
    expires_at = sess.expires_at
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    if expires_at <= datetime.now(timezone.utc):
        db.delete(sess)
        db.commit()
        return None
    return db.get(User, sess.user_id)


def revoke_session(db: Session, request: Request) -> None:
    raw_token = _extract_raw_token(request)
    if not raw_token:
        return
    sess = db.query(UserSession).filter_by(token_hash=_hash_token(raw_token)).first()
    if sess is not None:
        db.delete(sess)
        db.commit()


def set_session_cookie(response: Response, raw_token: str, request: Request) -> None:
    secure = os.environ.get("ECOMR_COOKIE_SECURE", "").lower() == "true" or request.url.scheme == "https"
    response.set_cookie(
        key=SESSION_COOKIE_NAME,
        value=raw_token,
        httponly=True,
        samesite="lax",
        secure=secure,
        max_age=SESSION_TTL_HOURS * 3600,
        path="/",
    )


def clear_session_cookie(response: Response) -> None:
    response.delete_cookie(key=SESSION_COOKIE_NAME, path="/")


def require_user(db: Session, request: Request) -> User:
    user = get_current_user(db, request)
    if user is None:
        raise HTTPException(status_code=401, detail="Authentication required")
    return user


def require_admin(db: Session, request: Request) -> User:
    user = require_user(db, request)
    if user.role != "admin":
        raise HTTPException(status_code=403, detail="Administrator access required")
    return user


def can_access_drive_path(user: User, rel_path: str) -> bool:
    """Admins may access any Drive path for moderation; regular users only their own users/<id>/ tree."""
    if user.role == "admin":
        return True
    parts = PurePosixPath(rel_path.lstrip("/")).parts
    return len(parts) >= 2 and parts[0] == "users" and parts[1] == str(user.id)


def require_same_origin(request: Request) -> None:
    """Block cross-site browser form POSTs (login/signup/logout CSRF)."""
    expected_host = (request.headers.get("host") or request.url.netloc or "").lower()
    origin = request.headers.get("origin", "").strip()
    if origin:
        if urlparse(origin).netloc.lower() != expected_host:
            raise HTTPException(status_code=403, detail="Cross-site request blocked")
        return
    referer = request.headers.get("referer", "").strip()
    if referer and urlparse(referer).netloc.lower() != expected_host:
        raise HTTPException(status_code=403, detail="Cross-site request blocked")


def check_login_rate_limit(db: Session, email: str, client_ip: str) -> None:
    """Throttle repeated failed login attempts per (email, IP) or IP without locking out owners on other IPs."""
    cutoff = datetime.now(timezone.utc) - timedelta(minutes=LOGIN_WINDOW_MINUTES)
    actor = email[:128]
    ip_tag = f"ip={client_ip[:64]}"
    pair_failures = (
        db.query(AuditLog)
        .filter(
            AuditLog.action == "login_failed",
            AuditLog.actor == actor,
            AuditLog.detail == ip_tag,
            AuditLog.created_at >= cutoff,
        )
        .count()
    )
    if pair_failures >= MAX_FAILED_LOGINS:
        raise HTTPException(status_code=429, detail="Too many failed login attempts. Try again in 15 minutes.")
    if client_ip:
        ip_failures = (
            db.query(AuditLog)
            .filter(
                AuditLog.action == "login_failed",
                AuditLog.detail == ip_tag,
                AuditLog.created_at >= cutoff,
            )
            .count()
        )
        if ip_failures >= MAX_FAILED_LOGINS * 3:
            raise HTTPException(status_code=429, detail="Too many failed login attempts from this IP.")


def record_failed_login(db: Session, email: str, client_ip: str) -> None:
    db.add(AuditLog(actor=email[:128], action="login_failed", detail=f"ip={client_ip[:64]}"))
    db.commit()
