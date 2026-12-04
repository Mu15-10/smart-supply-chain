from __future__ import annotations

import uuid

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app import main
from app.email import CapturingEmailSender
from app.main import EmailActionToken, User, engine

client = TestClient(main.app)
PASSWORD = "Madar!Secure2026"  # noqa: S105 — deterministic test credential


def _register(sender: CapturingEmailSender) -> tuple[str, dict]:
    email = f"email-{uuid.uuid4().hex[:10]}@example.com"
    response = client.post(
        "/auth/register",
        json={
            "email": email,
            "password": PASSWORD,
            "display_name": "Email user",
            "tenant_code": f"email-{uuid.uuid4().hex[:10]}",
            "tenant_name": "Email tenant",
        },
    )
    assert response.status_code == 201, response.text
    assert sender.messages[-1].to == email
    return email, response.json()["data"]


def test_registration_sends_verification_without_returning_token(monkeypatch):
    # Models the external email-verification contract; source is the 1-d-b security gate.
    sender = CapturingEmailSender()
    monkeypatch.setattr(main, "email_sender", sender)
    email, data = _register(sender)
    assert data["email"] == email
    assert "token" not in data
    token = sender.messages[-1].text.split("token: ", 1)[1].split("\n", 1)[0]
    verified = client.post("/auth/verify-email", json={"token": token})
    assert verified.status_code == 200, verified.text
    assert verified.json() == {"data": {"verified": True}}
    reused = client.post("/auth/verify-email", json={"token": token})
    assert reused.status_code == 400


def test_password_reset_is_generic_and_one_time(monkeypatch):
    # Models anti-enumeration and one-time reset semantics; source is the account-recovery contract.
    sender = CapturingEmailSender()
    monkeypatch.setattr(main, "email_sender", sender)
    email, _ = _register(sender)
    existing = client.post("/auth/password-reset/request", json={"email": email})
    missing = client.post("/auth/password-reset/request", json={"email": "missing@example.com"})
    assert existing.status_code == missing.status_code == 202
    assert existing.json() == missing.json() == {"data": {"accepted": True}}
    token = sender.messages[-1].text.split("token: ", 1)[1].split("\n", 1)[0]
    reset = client.post(
        "/auth/password-reset/confirm",
        json={"token": token, "new_password": "Madar!NewSecure2026"},
    )
    assert reset.status_code == 200, reset.text
    reused = client.post(
        "/auth/password-reset/confirm",
        json={"token": token, "new_password": "Madar!OtherSecure2026"},
    )
    assert reused.status_code == 400
    with Session(engine) as db:
        user = db.scalar(select(User).where(User.email == email))
        assert user is not None
        assert user.token_version == 1
        assert db.scalar(select(EmailActionToken).where(EmailActionToken.user_id == user.id)) is not None
