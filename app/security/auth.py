"""Authentication and authorization utilities for Admin API."""
from __future__ import annotations

import hashlib
import hmac
import time
from typing import Annotated
from fastapi import Depends, HTTPException, Security, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.config import get_settings
from app.db import get_db
from app.enums import AdminRole, ROLE_RANK
from app.models import AdminUser, MemberAccount, utcnow

bearer_scheme = HTTPBearer(auto_error=False)


def hash_password(password: str) -> str:
    salt = get_settings().secret_key[:16]
    return hashlib.sha256(f"{salt}:{password}".encode("utf-8")).hexdigest()


def verify_password(plain: str, hashed: str) -> bool:
    return hmac.compare_digest(hash_password(plain), hashed)


def generate_token(username: str, role: str, token_version: int) -> str:
    s = get_settings()
    exp = int(time.time()) + (s.admin_token_ttl_minutes * 60)
    payload = f"{username}|{role}|{token_version}|{exp}"
    sig = hmac.new(s.secret_key.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}|{sig}"


def decode_token(token: str) -> tuple[str, str, int]:
    s = get_settings()
    parts = token.split("|")
    if len(parts) != 5 or parts[0] == "member":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token format")
    username, role, ver_str, exp_str, sig = parts
    payload = f"{username}|{role}|{ver_str}|{exp_str}"
    expected_sig = hmac.new(s.secret_key.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()

    if not hmac.compare_digest(sig, expected_sig):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid token signature")
    if int(exp_str) < time.time():
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token expired")

    return username, role, int(ver_str)


def get_current_admin(
    creds: Annotated[HTTPAuthorizationCredentials | None, Security(bearer_scheme)],
    session: Annotated[Session, Depends(get_db)]
) -> AdminUser:
    if not creds:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing authorization header")
    username, role, token_ver = decode_token(creds.credentials)
    stmt = select(AdminUser).where(AdminUser.username == username, AdminUser.active.is_(True))
    admin = session.scalars(stmt).first()
    if not admin:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Admin user not found or inactive")
    if admin.token_version != token_ver:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Token has been revoked")
    return admin


def require_role(min_role: AdminRole):
    def role_checker(admin: Annotated[AdminUser, Depends(get_current_admin)]) -> AdminUser:
        user_rank = ROLE_RANK.get(admin.role, 0)
        req_rank = ROLE_RANK.get(min_role, 0)
        if user_rank < req_rank:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Insufficient admin privileges")
        return admin
    return role_checker


def seed_admin_user(session: Session, username: str = "admin", password: str = "", role: str = AdminRole.ADMIN):
    if not password or len(password) < 8:
        raise ValueError("Admin password must be provided via BECCI_ADMIN_PASSWORD (minimum 8 characters).")
    stmt = select(AdminUser).where(AdminUser.username == username)
    admin = session.scalars(stmt).first()
    if not admin:
        admin = AdminUser(
            username=username,
            password_hash=hash_password(password),
            role=role,
            active=True,
            created_at=utcnow(),
        )
        session.add(admin)
        session.commit()
    else:
        admin.password_hash = hash_password(password)
        admin.active = True
        session.commit()
    return admin


def bootstrap_admin_user(session: Session) -> AdminUser | None:
    """Safely bootstraps admin credentials from environment variables without hardcoded secrets.

    - In production (`BECCI_ENV=production`): fails fast if `BECCI_SECRET_KEY` is still the
      development default or if no active admin exists and `BECCI_ADMIN_PASSWORD` is unset.
    - In local development/test: seeds or updates the configured admin only when
      `BECCI_ADMIN_PASSWORD` is explicitly provided in environment / `.env`.
    """
    settings = get_settings()
    if settings.env.lower() == "production":
        if settings.secret_key == "CHANGE-ME-dev-only-secret" or len(settings.secret_key) < 24:
            raise RuntimeError("BECCI_SECRET_KEY must be set to a strong production secret (>= 24 chars).")
        has_active_admin = session.scalars(select(AdminUser).where(AdminUser.active.is_(True))).first() is not None
        if not settings.admin_password:
            if not has_active_admin:
                raise RuntimeError("BECCI_ADMIN_PASSWORD must be configured in production to bootstrap the admin user.")
            return None
        return seed_admin_user(session, username=settings.admin_username, password=settings.admin_password)

    # Local development / test: only seed/update when BECCI_ADMIN_PASSWORD is supplied
    if settings.admin_password:
        return seed_admin_user(session, username=settings.admin_username, password=settings.admin_password)
    return None


# --------------------------------------------------------------------------- Member Authentication (Isolated from Admin)
def generate_member_token(member_id: str, token_version: int) -> str:
    s = get_settings()
    exp = int(time.time()) + (s.admin_token_ttl_minutes * 60)
    payload = f"member|{member_id}|{token_version}|{exp}"
    sig = hmac.new(s.secret_key.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()
    return f"{payload}|{sig}"


def decode_member_token(token: str) -> tuple[str, int]:
    s = get_settings()
    parts = token.split("|")
    if len(parts) != 5 or parts[0] != "member":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid member token format")
    _, member_id, ver_str, exp_str, sig = parts
    payload = f"member|{member_id}|{ver_str}|{exp_str}"
    expected_sig = hmac.new(s.secret_key.encode("utf-8"), payload.encode("utf-8"), hashlib.sha256).hexdigest()

    if not hmac.compare_digest(sig, expected_sig):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid member token signature")
    if int(exp_str) < time.time():
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Member token expired")

    return member_id, int(ver_str)


def get_current_member(
    creds: Annotated[HTTPAuthorizationCredentials | None, Security(bearer_scheme)],
    session: Annotated[Session, Depends(get_db)],
) -> MemberAccount:
    if not creds:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Missing member authorization header")
    member_id, token_ver = decode_member_token(creds.credentials)
    member = session.get(MemberAccount, member_id)
    if not member or not member.active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Member account not found or inactive")
    if member.token_version != token_ver:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Member token has been revoked")
    return member

