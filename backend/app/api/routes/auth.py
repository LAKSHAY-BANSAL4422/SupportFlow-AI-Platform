from __future__ import annotations

import hashlib
import secrets
from datetime import timedelta

from fastapi import APIRouter, Depends, Request, Response
from fastapi.security import HTTPAuthorizationCredentials
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from app.api.serializers import user_out
from app.core.config import get_settings
from app.core.database import get_db, utcnow
from app.core.deps import Principal, access_ids, bearer, get_principal
from app.core.errors import Conflict, Forbidden, NotFound, Unauthorized
from app.core.mfa import verify_staff
from app.core.rate_limit import auth_limit
from app.core.security import account_allowed, create_access_token, hash_password, reserved_demo_email, verify_password
from app.models import Business, Customer, User
from app.models.enums import STAFF_ROLES, Role
from app.models.tenancy import AuthSession
from app.services.audit import audit

router = APIRouter(prefix="/api/auth", tags=["auth"])


class RegisterIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=8, max_length=128)
    full_name: str = Field(min_length=2, max_length=200)
    business_slug: str = Field(default="northwind", max_length=80)


class LoginIn(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)
    otp: str | None = Field(default=None, pattern=r"^[0-9]{6}$")


def csrf_guard(request: Request) -> None:
    # A cross-origin form cannot set this header. Browsers preflight custom headers.
    origin = request.headers.get("origin")
    settings = get_settings()
    if request.headers.get("X-SupportFlow-CSRF") != "1" or (origin is not None and origin not in settings.cors_origin_list):
        raise Forbidden("Untrusted authentication request")


def _cookie_name() -> str:
    return "__Host-sf_refresh" if get_settings().environment == "production" else "sf_refresh"


def _digest(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _issue(db: Session, response: Response, user: User, session: AuthSession | None = None) -> dict[str, object]:
    settings = get_settings()
    lifetime = timedelta(days=settings.refresh_token_days)
    token = secrets.token_urlsafe(32)
    if session is None:
        db.execute(delete(AuthSession).where(AuthSession.user_id == user.id, AuthSession.expires_at <= utcnow()))
        session = AuthSession(user_id=user.id, role=user.role.value)
        db.add(session)
    session.refresh_digest = _digest(token)
    session.expires_at = utcnow() + lifetime
    db.flush()
    access = create_access_token(user, session)
    db.commit()
    response.headers["Cache-Control"] = "no-store"
    response.set_cookie(
        _cookie_name(), token, max_age=int(lifetime.total_seconds()), httponly=True,
        secure=settings.environment == "production", samesite="strict", path="/",
    )
    return {"access_token": access, "token_type": "bearer", "user": user_out(user)}


@router.post("/register", dependencies=[Depends(csrf_guard), Depends(auth_limit)])
def register(body: RegisterIn, request: Request, response: Response, db: Session = Depends(get_db)) -> dict[str, object]:
    """Public registration creates CUSTOMER accounts only. Staff accounts are created by admins."""
    business = db.scalars(select(Business).where(Business.slug == body.business_slug)).first()
    if business is None:
        raise NotFound("Business not found")
    email = body.email.lower()
    if reserved_demo_email(email):
        raise Forbidden("Demo accounts are disabled")
    if db.scalars(select(User).where(User.email == email)).first():
        raise Conflict("An account with this email already exists")
    user = User(business_id=business.id, email=email, full_name=body.full_name, password_hash=hash_password(body.password), role=Role.CUSTOMER)
    db.add(user)
    db.flush()
    customer = db.scalars(select(Customer).where(Customer.business_id == business.id, Customer.email == email)).first()
    if customer is None:
        customer = Customer(business_id=business.id, email=email, full_name=body.full_name)
        db.add(customer)
    customer.user_id = user.id
    audit(db, business_id=business.id, actor=f"user:{user.id}", action="auth.registered", entity_type="user", entity_id=user.id, summary=f"Customer {email} registered", ip=request.client.host if request.client else None)
    return _issue(db, response, user)


@router.post("/login", dependencies=[Depends(csrf_guard), Depends(auth_limit)])
def login(body: LoginIn, request: Request, response: Response, db: Session = Depends(get_db)) -> dict[str, object]:
    """Staff must supply the six-digit authenticator code in otp."""
    user = db.scalar(select(User).where(User.email == body.email.lower()).with_for_update())
    if user is None or not account_allowed(user) or not verify_password(body.password, user.password_hash):
        raise Unauthorized("Invalid email or password")
    if user.role in STAFF_ROLES:
        verify_staff(user, body.otp)
    audit(db, business_id=user.business_id, actor=f"user:{user.id}", action="auth.login", entity_type="user", entity_id=user.id, summary=f"{user.email} signed in", ip=request.client.host if request.client else None)
    return _issue(db, response, user)


@router.post("/refresh", dependencies=[Depends(csrf_guard), Depends(auth_limit)])
def refresh(request: Request, response: Response, db: Session = Depends(get_db)) -> dict[str, object]:
    """Exchange the HttpOnly cookie for an access token and rotate the cookie."""
    token = request.cookies.get(_cookie_name())
    if not token:
        raise Unauthorized("Missing refresh cookie")
    # PostgreSQL rechecks the digest after waiting on a concurrent rotation.
    session = db.scalar(select(AuthSession).where(AuthSession.refresh_digest == _digest(token)).with_for_update())
    if session is None or session.expires_at <= utcnow():
        raise Unauthorized("Invalid or expired session")
    user = db.get(User, session.user_id)
    if not user or not account_allowed(user) or session.role != user.role.value:
        db.delete(session)
        db.commit()
        raise Unauthorized("Session no longer valid")
    return _issue(db, response, user, session)


@router.post("/logout", dependencies=[Depends(csrf_guard)], status_code=204)
def logout(
    request: Request,
    response: Response,
    creds: HTTPAuthorizationCredentials | None = Depends(bearer),
    db: Session = Depends(get_db),
) -> None:
    """Revoke this device's session and expire its refresh cookie."""
    token = request.cookies.get(_cookie_name())
    if token:
        db.execute(delete(AuthSession).where(AuthSession.refresh_digest == _digest(token)))
    # A parallel refresh may already have replaced the cookie digest. The access
    # token still identifies the session, even if the browser lost the cookie.
    if creds:
        try:
            user_id, session_id = access_ids(creds)
        except Unauthorized:
            pass  # An expired access token must not prevent cookie-based logout.
        else:
            db.execute(delete(AuthSession).where(AuthSession.id == session_id, AuthSession.user_id == user_id))
    db.commit()
    response.delete_cookie(_cookie_name(), path="/", secure=get_settings().environment == "production", httponly=True, samesite="strict")
    response.headers["Cache-Control"] = "no-store"


@router.get("/me")
def me(principal: Principal = Depends(get_principal), db: Session = Depends(get_db)) -> dict[str, object]:
    business = db.get(Business, principal.business_id)
    return {
        "user": user_out(principal.user),
        "customer_id": str(principal.customer_id) if principal.customer_id else None,
        "business": {"id": str(business.id), "name": business.name, "currency": business.currency} if business else None,
    }
