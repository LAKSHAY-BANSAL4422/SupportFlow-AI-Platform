"""Password hashing and JWT helpers."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import bcrypt
import jwt

from app.core.config import get_settings
from app.core.database import utcnow
from app.models import User
from app.models.tenancy import AuthSession


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode("utf-8")[:72], bcrypt.gensalt(rounds=12)).decode()


def verify_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode("utf-8")[:72], hashed.encode())
    except ValueError:
        return False


def account_allowed(user: User) -> bool:
    return user.is_active and not reserved_demo_email(user.email)


def reserved_demo_email(email: str) -> bool:
    return get_settings().environment == "production" and email.lower().endswith(".demo")


def create_access_token(user: User, session: AuthSession) -> str:
    s = get_settings()
    now = utcnow()
    payload = {
        "sub": str(user.id),
        "sid": str(session.id),
        "bid": str(user.business_id),
        "role": user.role.value,
        "type": "access",
        "iat": now,
        "exp": now + timedelta(minutes=s.access_token_minutes),
        "jti": uuid.uuid4().hex,
    }
    return jwt.encode(payload, s.jwt_secret, algorithm=s.jwt_algorithm)


def decode_access_token(token: str) -> dict[str, Any]:
    s = get_settings()
    payload = jwt.decode(token, s.jwt_secret, algorithms=[s.jwt_algorithm], options={"require": ["sub", "sid", "exp"]})
    if payload.get("type") != "access":
        raise jwt.InvalidTokenError("wrong token type")
    return payload
