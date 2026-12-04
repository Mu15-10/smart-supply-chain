from __future__ import annotations

import base64
import secrets
import uuid
from datetime import UTC, datetime

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import main
from app.email import CapturingEmailSender
from app.main import PlatformAdmin, PlatformAdminRecoveryCode, Tenant, User, engine

client = TestClient(main.app)
PASSWORD = "Madar!Platform2026"  # noqa: S105 — deterministic test credential


def _create_platform_admin(recovery_code: str) -> tuple[str, bytes]:
    email = f"platform-{uuid.uuid4().hex[:10]}@example.com"
    secret = secrets.token_bytes(20)
    encoded_secret = base64.b32encode(secret).decode().rstrip("=")
    with Session(engine) as db:
        admin = PlatformAdmin(
            id=str(uuid.uuid4()),
            email=email,
            password_hash=main._argon2_hash(PASSWORD),
            totp_secret_ciphertext=main._platform_totp_fernet().encrypt(encoded_secret.encode()).decode(),
        )
        db.add(admin)
        db.flush()
        db.add(
            PlatformAdminRecoveryCode(
                id=str(uuid.uuid4()),
                platform_admin_id=admin.id,
                code_hash=main._recovery_code_hash(recovery_code),
            )
        )
        db.commit()
    return email, secret


def test_platform_login_requires_totp_and_uses_separate_jwt_contract():
    # Models the platform/customer trust-boundary contract; source is the 1-d-b platform-admin gate.
    email, secret = _create_platform_admin("RECOVERY-ONE")
    bad = client.post(
        "/platform/auth/login",
        json={"email": email, "password": PASSWORD, "totp_code": "000000"},
    )
    assert bad.status_code == 401
    counter = int(datetime.now(UTC).timestamp()) // 30
    code = main._totp_code(secret, counter)
    logged_in = client.post(
        "/platform/auth/login",
        json={"email": email, "password": PASSWORD, "totp_code": code},
    )
    assert logged_in.status_code == 200, logged_in.text
    token = logged_in.json()["access_token"]
    claims = main.jwt.decode(
        token,
        main.settings.platform_admin_jwt_secret,
        algorithms=["HS256"],
        audience=main.settings.platform_admin_jwt_audience,
        issuer=main.settings.platform_admin_jwt_issuer,
    )
    assert claims["scope"] == "platform_admin"
    customer_route = client.get("/users", headers={"Authorization": f"Bearer {token}"})
    assert customer_route.status_code == 401


def test_recovery_code_is_one_time_and_platform_invitation_creates_tenant(monkeypatch):
    # Models one-time recovery and platform-mediated tenant provisioning; source is the 1-d-b gate.
    sender = CapturingEmailSender()
    monkeypatch.setattr(main, "email_sender", sender)
    email, _ = _create_platform_admin("RECOVERY-ONLY")
    login = client.post(
        "/platform/auth/login",
        json={"email": email, "password": PASSWORD, "totp_code": "RECOVERY-ONLY"},
    )
    assert login.status_code == 200, login.text
    second_use = client.post(
        "/platform/auth/login",
        json={"email": email, "password": PASSWORD, "totp_code": "RECOVERY-ONLY"},
    )
    assert second_use.status_code == 401

    invited_email = f"tenant-owner-{uuid.uuid4().hex[:10]}@example.com"
    created = client.post(
        "/platform/tenants/invitations",
        headers={"Authorization": f"Bearer {login.json()['access_token']}"},
        json={
            "email": invited_email,
            "tenant_code": f"tenant-{uuid.uuid4().hex[:10]}",
            "tenant_name": "Provisioned tenant",
        },
    )
    assert created.status_code == 201, created.text
    assert "token" in created.json()["data"]
    accepted = client.post(
        "/platform/tenants/accept-invitation",
        json={"token": created.json()["data"]["token"], "password": PASSWORD, "display_name": "Owner"},
    )
    assert accepted.status_code == 201, accepted.text
    result = accepted.json()["data"]
    with Session(engine) as db:
        assert db.scalar(select(Tenant).where(Tenant.id == result["tenant_id"])) is not None
        assert db.scalar(select(User).where(User.id == result["id"], User.email == invited_email)) is not None
