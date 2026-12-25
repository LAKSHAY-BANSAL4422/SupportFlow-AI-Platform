"""TOTP secrets are provisioned only from a trusted operator's terminal."""

from datetime import timedelta

import pyotp
from cryptography.fernet import Fernet, InvalidToken

from app.core.config import get_settings
from app.core.database import utcnow
from app.core.errors import Unauthorized
from app.models import User


def encryption_key() -> Fernet:
    key = get_settings().mfa_encryption_key
    if not key or key == get_settings().jwt_secret:
        raise RuntimeError("Configure a separate MFA_ENCRYPTION_KEY using Fernet.generate_key()")
    return Fernet(key)


def check_code(secret: str, code: str, last_step: int | None) -> int:
    totp = pyotp.TOTP(secret)
    now = utcnow()
    # A code typed just before the window changes can arrive after password verification.
    for instant in (now, now - timedelta(seconds=totp.interval)):
        step = totp.timecode(instant)
        if (last_step is None or step > last_step) and totp.verify(code, for_time=instant):
            return step
    raise Unauthorized("Invalid or already used authenticator code", code="mfa_required")


def verify_staff(user: User, code: str | None) -> None:
    """Caller locks the user row until the consumed time step and session commit together."""
    if not user.mfa_secret:
        raise Unauthorized("Contact your administrator to enroll an authenticator", code="mfa_setup_required")
    if not code:
        raise Unauthorized("Enter your six-digit authenticator code", code="mfa_required")
    try:
        secret = encryption_key().decrypt(user.mfa_secret).decode()
    except InvalidToken as exc:
        raise Unauthorized("Authenticator unavailable. Contact your administrator.") from exc
    user.mfa_last_step = check_code(secret, code, user.mfa_last_step)
