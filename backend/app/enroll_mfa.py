"""Run python -m app.enroll_mfa EMAIL from a trusted terminal with the staff member."""

import argparse
from getpass import getpass

import pyotp
from sqlalchemy import delete, select

from app.core.database import SessionLocal
from app.core.errors import Unauthorized
from app.core.mfa import check_code, encryption_key
from app.core.security import account_allowed
from app.models import User
from app.models.enums import STAFF_ROLES
from app.models.tenancy import AuthSession
from app.services.audit import audit


def enroll(email: str, *, reset: bool = False) -> None:
    key = encryption_key()
    with SessionLocal.begin() as db:
        user = db.scalar(select(User).where(User.email == email.lower()).with_for_update())
        if not user or not account_allowed(user) or user.role not in STAFF_ROLES:
            raise SystemExit("Active staff account required")
        if user.mfa_secret and not reset:
            raise SystemExit("Already enrolled. Verify identity before using --reset.")
        secret = pyotp.random_base32()
        print(f"Add SupportFlow ({user.email}) as a time-based account in your authenticator. Setup key: {secret}")
        try:
            user.mfa_last_step = check_code(secret, getpass("Current six-digit code: ").strip(), None)
        except Unauthorized as exc:
            raise SystemExit("Invalid code. Enrollment unchanged.") from exc
        user.mfa_secret = key.encrypt(secret.encode()).decode()
        db.execute(delete(AuthSession).where(AuthSession.user_id == user.id))
        audit(db, business_id=user.business_id, actor="operator", action="auth.mfa_enrolled", entity_type="user", entity_id=user.id, summary="Staff authenticator provisioned")
    print("Authenticator enrolled. Wait for the next code before signing in.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("email")
    parser.add_argument("--reset", action="store_true")
    args = parser.parse_args()
    enroll(args.email, reset=args.reset)
