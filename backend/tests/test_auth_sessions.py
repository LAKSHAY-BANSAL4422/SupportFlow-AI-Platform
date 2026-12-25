"""Session lifecycle tests use separate cookie jars and the real Postgres transaction boundaries."""

import hashlib
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pyotp
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import enroll_mfa
from app.core.config import get_settings
from app.core.database import utcnow
from app.core.errors import Unauthorized
from app.core.mfa import check_code, encryption_key
from app.core.security import hash_password
from app.main import app
from app.models import User
from app.models.enums import STAFF_ROLES, Role
from app.models.tenancy import AuthSession
from app.seed import reset_db, seed
from tests.conftest import CSRF, make_customer, northwind

LOGIN = "/api/auth/login"
REFRESH = "/api/auth/refresh"
LOGOUT = "/api/auth/logout"
ME = "/api/auth/me"
CUSTOMER = {"email": "priya@customer.demo", "password": "Customer@123"}


def browser() -> TestClient:
    return TestClient(app, base_url="https://testserver", headers=CSRF)


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def test_totp_crossing_a_window_is_accepted_once(monkeypatch: pytest.MonkeyPatch) -> None:
    now = utcnow()
    monkeypatch.setattr("app.core.mfa.utcnow", lambda: now)
    totp = pyotp.TOTP(pyotp.random_base32())
    previous = now - timedelta(seconds=30)
    code = totp.at(previous)
    step = check_code(totp.secret, code, None)
    assert step == totp.timecode(previous)
    with pytest.raises(Unauthorized):
        check_code(totp.secret, code, step)


def test_rotation_and_logout_only_affect_one_session(db: Session) -> None:
    first, other = browser(), browser()
    login = first.post(LOGIN, json=CUSTOMER)
    other_token = other.post(LOGIN, json=CUSTOMER).json()["access_token"]
    assert login.headers["cache-control"] == "no-store"
    assert "refresh_token" not in login.json()
    original = login.cookies["sf_refresh"]
    digest = hashlib.sha256(original.encode()).hexdigest()
    assert db.scalar(select(AuthSession).where(AuthSession.refresh_digest == digest))
    assert browser().post(REFRESH, json={"refresh_token": original}).status_code == 401
    rotated = first.post(REFRESH)
    current = rotated.cookies["sf_refresh"]
    assert current != original and "refresh_token" not in rotated.json()
    assert not db.scalar(select(AuthSession).where(AuthSession.refresh_digest == digest))
    assert browser().post(REFRESH, headers={"Cookie": f"sf_refresh={original}"}).status_code == 401
    assert first.get(ME, headers=bearer(rotated.json()["access_token"])).status_code == 200
    assert first.post(LOGOUT).status_code == 204
    assert "sf_refresh" not in first.cookies
    assert first.post(LOGOUT).status_code == 204
    for result in (login, rotated):
        assert first.get(ME, headers=bearer(result.json()["access_token"])).status_code == 401
    assert browser().post(REFRESH, headers={"Cookie": f"sf_refresh={current}"}).status_code == 401
    assert other.get(ME, headers=bearer(other_token)).status_code == 200
    assert other.post(REFRESH).status_code == 200


def test_logout_with_pre_rotation_credentials_revokes_the_rotated_session() -> None:
    client = browser()
    old = client.post(LOGIN, json=CUSTOMER)
    new = client.post(REFRESH)
    headers = {**bearer(old.json()["access_token"]), "Cookie": "sf_refresh=" + old.cookies["sf_refresh"]}
    assert browser().post(LOGOUT, headers=headers).status_code == 204
    assert client.get(ME, headers=bearer(new.json()["access_token"])).status_code == 401
    assert client.post(REFRESH).status_code == 401


def test_concurrent_refresh_has_one_winner() -> None:
    token = browser().post(LOGIN, json=CUSTOMER).cookies["sf_refresh"]

    def exchange() -> int:
        return browser().post(REFRESH, headers={"Cookie": f"sf_refresh={token}"}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = [pool.submit(exchange) for _ in range(2)]
        assert sorted(result.result() for result in results) == [200, 401]


@pytest.mark.parametrize("path", [LOGIN, "/api/auth/register", REFRESH, LOGOUT])
def test_csrf_header_and_origin_required(path: str) -> None:
    client = browser()
    client.post(LOGIN, json=CUSTOMER)
    assert client.post(path, headers={"Origin": "https://untrusted.example"}, json=CUSTOMER).status_code == 403
    assert client.post(path, headers={"X-SupportFlow-CSRF": ""}, json=CUSTOMER).status_code == 403
    assert client.post(REFRESH, headers={"Origin": get_settings().cors_origin_list[0]}).status_code == 200


@pytest.mark.parametrize("change", ["expire", "deactivate", "promote"])
def test_session_rechecks_account_and_expiration(db: Session, change: str) -> None:
    customer = make_customer(db, with_login=True)
    client = browser()
    result = client.post(LOGIN, json={**CUSTOMER, "email": customer.email})
    session = db.scalars(select(AuthSession).where(AuthSession.user_id == customer.user_id)).one()
    user = db.get(User, customer.user_id)
    assert user
    if change == "expire":
        session.expires_at = utcnow() - timedelta(seconds=1)
    elif change == "deactivate":
        user.is_active = False
    else:
        user.role = Role.ADMIN
    db.commit()
    assert client.get(ME, headers=bearer(result.json()["access_token"])).status_code == 401
    assert client.post(REFRESH).status_code == 401


def test_production_rejects_missing_mfa_key(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(get_settings(), "environment", "production")
    monkeypatch.setattr(get_settings(), "mfa_encryption_key", "")
    with pytest.raises(RuntimeError, match="MFA_ENCRYPTION_KEY"), TestClient(app):
        pass


def test_production_cookies_and_demo_restrictions(db: Session, monkeypatch: pytest.MonkeyPatch) -> None:
    demo = browser()
    old = demo.post(LOGIN, json=CUSTOMER)
    customer = make_customer(db, with_login=True)
    monkeypatch.setattr(get_settings(), "environment", "production")
    monkeypatch.setattr("app.core.rate_limit._hit", lambda *args: None)
    assert demo.get(ME, headers=bearer(old.json()["access_token"])).status_code == 401
    demo.cookies.set("__Host-sf_refresh", old.cookies["sf_refresh"])
    assert demo.post(REFRESH).status_code == 401
    assert demo.post(LOGIN, json=CUSTOMER).status_code == 401
    assert demo.post("/api/auth/register", json={**CUSTOMER, "full_name": "Demo"}).status_code == 403
    for operation in (seed, reset_db):
        with pytest.raises(RuntimeError, match="production"):
            operation()
    client = browser()
    response = client.post(LOGIN, json={**CUSTOMER, "email": customer.email})
    assert response.status_code == 200
    for result in (response, client.post(REFRESH), client.post(LOGOUT)):
        cookie = result.headers["set-cookie"].lower()
        assert all(part in cookie for part in ("__host-sf_refresh=", "secure", "httponly", "samesite=strict", "path=/"))
        assert "domain=" not in cookie


@pytest.mark.parametrize("role", STAFF_ROLES)
def test_staff_must_enroll_and_cannot_reuse_codes(db: Session, role: Role, monkeypatch: pytest.MonkeyPatch) -> None:
    email = f"staff-{uuid.uuid4().hex}@example.com"
    payload = {"email": email, "password": "test-staff-secret"}
    user = User(email=email, full_name="Test Staff", role=role, business_id=northwind(db).id, password_hash=hash_password(payload["password"]))
    db.add(user)
    db.commit()
    client = browser()
    blocked = client.post(LOGIN, json=payload)
    assert blocked.status_code == 401 and blocked.json()["error"]["code"] == "mfa_setup_required"
    assert not blocked.cookies
    secret = pyotp.random_base32()
    monkeypatch.setattr(enroll_mfa.pyotp, "random_base32", lambda: secret)
    now = utcnow()
    monkeypatch.setattr("app.core.mfa.utcnow", lambda: now)
    monkeypatch.setattr(enroll_mfa, "getpass", lambda _: pyotp.TOTP(secret).at(now))
    enroll_mfa.enroll(email)
    db.refresh(user)
    assert user.mfa_secret != secret and encryption_key().decrypt(user.mfa_secret).decode() == secret
    # Simulate the next time window without sleeping or changing the system clock.
    now += timedelta(seconds=30)
    code = pyotp.TOTP(secret).at(now)
    wrong = str((int(code) + 1) % 1000000).zfill(6)
    for body in (payload, {**payload, "otp": wrong}):
        failure = client.post(LOGIN, json=body)
        assert failure.status_code == 401 and "access_token" not in failure.json() and not failure.cookies
    success = client.post(LOGIN, json={**payload, "otp": code})
    assert success.status_code == 200
    assert client.post(LOGIN, json={**payload, "otp": code}).status_code == 401
    assert client.post(REFRESH).status_code == 200
    with pytest.raises(SystemExit, match="Already enrolled"):
        enroll_mfa.enroll(email)
    enroll_mfa.enroll(email, reset=True)
    assert client.get(ME, headers=bearer(success.json()["access_token"])).status_code == 401
    assert client.post(REFRESH).status_code == 401
