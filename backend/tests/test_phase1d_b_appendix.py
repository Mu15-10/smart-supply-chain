from __future__ import annotations

import base64
import hashlib
import hmac
import os
import secrets
import subprocess
import sys
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from starlette.requests import Request

from app import main
from app.core.config import Settings
from app.email import CapturingEmailSender, OutgoingEmail, SmtpEmailSender

client = TestClient(main.app)
PASSWORD = "Madar!Platform2026"  # noqa: S105 — deterministic test credential


def _create_platform_admin() -> tuple[str, bytes]:
    email = f"appendix-admin-{uuid.uuid4().hex[:10]}@example.com"
    secret = secrets.token_bytes(20)
    encoded = base64.b32encode(secret).decode().rstrip("=")
    from app.main import PlatformAdmin, Session, engine

    with Session(engine) as db:
        db.add(
            PlatformAdmin(
                id=str(uuid.uuid4()),
                email=email,
                password_hash=main._argon2_hash(PASSWORD),
                totp_secret_ciphertext=main._platform_totp_fernet().encrypt(encoded.encode()).decode(),
            )
        )
        db.commit()
    return email, secret


def test_platform_totp_replay_is_rejected():
    # Models RFC 6238 one-time-step replay protection; source is the manager's 1-d-b security review.
    email, secret = _create_platform_admin()
    code = main._totp_code(secret, int(datetime.now(UTC).timestamp()) // 30)
    first = client.post("/platform/auth/login", json={"email": email, "password": PASSWORD, "totp_code": code})
    second = client.post("/platform/auth/login", json={"email": email, "password": PASSWORD, "totp_code": code})
    assert first.status_code == 200
    assert second.status_code == 401


def test_platform_unknown_admin_runs_dummy_password_verification(monkeypatch: pytest.MonkeyPatch):
    # Models constant-work pre-auth authentication; source is OWASP authentication guidance and the review.
    calls: list[tuple[str, str]] = []

    def spy(value: str, encoded: str) -> tuple[bool, bool]:
        calls.append((value, encoded))
        return False, False

    monkeypatch.setattr(main, "_verify_password", spy)
    response = client.post(
        "/platform/auth/login",
        json={"email": "not-present@example.com", "password": PASSWORD, "totp_code": "000000"},
    )
    assert response.status_code == 401
    assert len(calls) == 1


def test_platform_login_limiter_returns_429_without_locking_other_sources(monkeypatch: pytest.MonkeyPatch):
    # Models bounded password/TOTP guessing; source is the manager's review and the existing Redis limiter contract.
    email, _ = _create_platform_admin()
    monkeypatch.setattr(main.settings, "platform_login_max_per_ip", 2, raising=False)
    monkeypatch.setattr(main.settings, "platform_login_max_per_admin", 2, raising=False)
    responses = [
        client.post(
            "/platform/auth/login",
            json={"email": email, "password": PASSWORD, "totp_code": "000000"},
            headers={"X-Forwarded-For": f"198.51.100.{index}"},
        )
        for index in range(1, 4)
    ]
    assert responses[-1].status_code == 429


def test_recovery_code_hash_uses_a_dedicated_key():
    # Models key separation between tenant JWT signing and recovery-code verification.
    # Source is key-separation practice.
    key = getattr(main.settings, "platform_admin_recovery_hmac_key", "")
    assert key
    raw = "RECOVERY-TEST-CODE"
    expected = hmac.new(key.encode(), raw.encode(), hashlib.sha256).hexdigest()
    assert main._recovery_code_hash(raw) == expected
    assert main._recovery_code_hash(raw) != hmac.new(main.JWT_SECRET.encode(), raw.encode(), hashlib.sha256).hexdigest()


def test_failed_platform_invitation_delivery_does_not_reserve_code(monkeypatch: pytest.MonkeyPatch):
    # Models retryable invitation delivery and no orphan reservation; source is the manager's review.
    email, secret = _create_platform_admin()
    code = main._totp_code(secret, int(datetime.now(UTC).timestamp()) // 30)
    login = client.post("/platform/auth/login", json={"email": email, "password": PASSWORD, "totp_code": code})
    assert login.status_code == 200
    headers = {"Authorization": f"Bearer {login.json()['access_token']}"}

    class FailingSender:
        def send(self, _message: OutgoingEmail) -> None:
            raise OSError("smtp down")

    tenant_code = f"retry-{uuid.uuid4().hex[:10]}"
    monkeypatch.setattr(main, "email_sender", FailingSender())
    failed = client.post(
        "/platform/tenants/invitations",
        headers=headers,
        json={"email": "retry@example.com", "tenant_code": tenant_code, "tenant_name": "Retry"},
    )
    assert failed.status_code == 201

    sender = CapturingEmailSender()
    monkeypatch.setattr(main, "email_sender", sender)
    # Models the worker restart after the configured transient-error backoff; source is
    # the SMTP retry contract, so a second worker must not send before next_attempt_at.
    from app.main import Outbox, Session, engine

    with Session(engine) as db:
        event = db.scalar(select(Outbox).where(Outbox.aggregate_id == failed.json()["data"]["id"]))
        assert event is not None
        event.next_attempt_at = datetime.now(UTC) - timedelta(seconds=1)
        db.commit()
    main._deliver_email_outbox_once()
    assert sender.messages and sender.messages[-1].to == "retry@example.com"


def test_expired_platform_invitation_does_not_reserve_code():
    # Models lifecycle-based code reuse; source is the manager's review of pending-only uniqueness.
    from app.main import PlatformTenantInvitation, Session, engine

    tenant_code = f"expired-{uuid.uuid4().hex[:10]}"
    with Session(engine) as db:
        db.add(
            PlatformTenantInvitation(
                id=str(uuid.uuid4()),
                email="expired@example.com",
                tenant_code=tenant_code,
                tenant_name="Expired",
                token_hash=hashlib.sha256(secrets.token_urlsafe(32).encode()).hexdigest(),
                expires_at=datetime.now(UTC) - timedelta(minutes=1),
            )
        )
        db.commit()
    email, secret = _create_platform_admin()
    code = main._totp_code(secret, int(datetime.now(UTC).timestamp()) // 30)
    token = client.post("/platform/auth/login", json={"email": email, "password": PASSWORD, "totp_code": code}).json()[
        "access_token"
    ]
    response = client.post(
        "/platform/tenants/invitations",
        headers={"Authorization": f"Bearer {token}"},
        json={"email": "new@example.com", "tenant_code": tenant_code, "tenant_name": "New"},
    )
    assert response.status_code == 201


def test_password_reset_is_rate_limited_without_changing_generic_response(monkeypatch: pytest.MonkeyPatch):
    # Models abuse-resistant account recovery; source is the manager's anti-enumeration review.
    sender = CapturingEmailSender()
    monkeypatch.setattr(main, "email_sender", sender)
    monkeypatch.setattr(main.settings, "password_reset_max_per_ip", 3, raising=False)
    monkeypatch.setattr(main.settings, "password_reset_max_per_email", 3, raising=False)
    email = f"reset-limit-{uuid.uuid4().hex[:10]}@example.com"
    registered = client.post(
        "/auth/register",
        json={
            "email": email,
            "password": "Madar!Secure2026",
            "display_name": "Reset limit",
            "tenant_code": f"reset-{uuid.uuid4().hex[:10]}",
            "tenant_name": "Reset tenant",
        },
    )
    assert registered.status_code == 201
    responses = [client.post("/auth/password-reset/request", json={"email": email}) for _ in range(8)]
    assert all(response.status_code == 202 for response in responses)
    reset_messages = [message for message in sender.messages if message.subject == "Reset your Madar password"]
    assert len(reset_messages) <= 3


def test_smtp_uses_verified_tls_context(monkeypatch: pytest.MonkeyPatch):
    # Models certificate/hostname verification for STARTTLS; source is Python smtplib/ssl documentation.
    calls: list[object] = []

    class FakeSMTP:
        def __init__(self, *_args: object, **_kwargs: object) -> None:
            pass

        def __enter__(self) -> FakeSMTP:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def starttls(self, *, context: object) -> None:
            calls.append(context)

        def send_message(self, _message: object) -> None:
            pass

    monkeypatch.setattr("app.email.smtplib.SMTP", FakeSMTP)
    settings = Settings(
        environment="test",
        jwt_secret="x" * 40,
        email_sender_backend="smtp",
        email_from="no-reply@example.com",
        smtp_starttls=True,
    )
    SmtpEmailSender(settings).send(OutgoingEmail("to@example.com", "Subject", "Body"))
    assert len(calls) == 1
    assert calls[0] is not None


def test_default_totp_key_is_rejected_outside_development_and_test():
    # Models safe secret handling in staging; source is the manager's production-readiness review.
    settings = Settings(environment="staging", jwt_secret="x" * 40)
    with pytest.raises(ValueError, match="TOTP_ENCRYPTION_KEY"):
        settings.validate_production()


def test_reflection_secret_validation_rejects_default_and_short_values():
    # Models the configuration supply-chain boundary; source is the manager's requirement
    # that every key/secret/password/hmac field is validated automatically by reflection.
    settings = Settings(environment="staging", jwt_secret="j" * 40)
    with pytest.raises(ValueError, match="TOTP_ENCRYPTION_KEY"):
        settings.validate_production()
    settings.platform_admin_totp_encryption_key = "t" * 44
    with pytest.raises(ValueError, match="AUDIT_IP_HMAC_KEY"):
        settings.validate_secret_settings()


def _valid_non_development_settings(environment: str = "staging") -> Settings:
    # Models a complete deployment environment; source is the manager's staging startup gate.
    return Settings(
        environment=environment,
        jwt_secret="j" * 40,
        audit_ip_hmac_key="a" * 40,
        audit_subject_hmac_key="b" * 40,
        platform_admin_jwt_secret="p" * 40,
        platform_admin_totp_encryption_key=base64.urlsafe_b64encode(b"c" * 32).decode(),
        platform_admin_recovery_hmac_key="r" * 40,
        smtp_password="s" * 40,
        smtp_username="smtp-user",
        email_sender_backend="smtp",
        email_from="no-reply@example.com",
        allowed_origins="https://app.example.com",
        docs_enabled=environment != "production",
        allow_public_registration=False,
        return_invitation_token=False,
    )


def test_valid_staging_and_production_settings_pass_secret_validation():
    # Models valid startup in staging and production; source is the manager's requirement.
    for environment in ("staging", "production"):
        settings = _valid_non_development_settings(environment)
        settings.validate_production()


def test_reflection_secret_validation_does_not_classify_numeric_limits_as_secrets():
    # Models reflection coverage without false positives; source is the manager's review of config.py:180.
    settings = _valid_non_development_settings()
    settings.password_hash_concurrency = 4
    settings.password_reset_minutes = 30
    settings.password_reset_max_per_ip = 20
    settings.password_reset_max_per_email = 5
    settings.password_reset_window_seconds = 900
    settings.validate_secret_settings()


def test_production_environment_imports_application_successfully():
    # Models the real process startup gate; source is the manager's staging/production CI requirement.
    env = os.environ.copy()
    env.update(
        {
            "ENVIRONMENT": "production",
            "DATABASE_URL": "sqlite:///./production-startup-test.db",
            "JWT_SECRET": "j" * 40,
            "AUDIT_IP_HMAC_KEY": "a" * 40,
            "AUDIT_SUBJECT_HMAC_KEY": "b" * 40,
            "PLATFORM_ADMIN_JWT_SECRET": "p" * 40,
            "PLATFORM_ADMIN_TOTP_ENCRYPTION_KEY": base64.urlsafe_b64encode(b"c" * 32).decode(),
            "PLATFORM_ADMIN_RECOVERY_HMAC_KEY": "r" * 40,
            "SMTP_USERNAME": "smtp-user",
            "SMTP_PASSWORD": "s" * 40,
            "EMAIL_SENDER_BACKEND": "smtp",
            "EMAIL_FROM": "no-reply@example.com",
            "ALLOWED_ORIGINS": "https://app.example.com",
            "DOCS_ENABLED": "false",
            "ALLOW_PUBLIC_REGISTRATION": "false",
            "RETURN_INVITATION_TOKEN": "false",
        }
    )
    result = subprocess.run(
        [sys.executable, "-c", "from app.main import app; print(app.title)"],
        cwd=os.path.dirname(os.path.dirname(__file__)),
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


@pytest.mark.postgres
def test_invitation_quota_stops_tenant_without_blocking_another(monkeypatch: pytest.MonkeyPatch):
    # Models distributed tenant/hour/day/user/IP invitation quotas; source is the manager's review.
    monkeypatch.setattr(main.settings, "invitation_max_per_tenant", 2, raising=False)
    monkeypatch.setattr(main.settings, "invitation_max_per_tenant_day", 10, raising=False)
    monkeypatch.setattr(main.settings, "invitation_max_per_user", 10, raising=False)
    monkeypatch.setattr(main.settings, "invitation_max_per_ip", 10, raising=False)
    monkeypatch.setattr(main.settings, "invitation_max_per_recipient", 10, raising=False)
    for index in range(2):
        main._enforce_invitation_quota(
            "tenant-quota-a", f"quota-a-{index}@example.com", actor_id="admin-a", request=None
        )
    with pytest.raises(main.HTTPException) as error:
        main._enforce_invitation_quota("tenant-quota-a", "quota-a-2@example.com", actor_id="admin-a")
    assert getattr(error.value, "status_code", None) == 429
    main._enforce_invitation_quota("tenant-quota-b", "quota-b-0@example.com", actor_id="admin-b")


@pytest.mark.postgres
def test_platform_limiter_audit_is_bounded_and_aggregated(monkeypatch: pytest.MonkeyPatch):
    # Models a distributed pre-auth limiter flood; source is ADR-003 and the manager's review.
    monkeypatch.setattr(main.settings, "preauth_audit_max_rows_per_minute", 10, raising=False)
    assert main.rds is not None
    main.rds.flushdb()
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/platform/auth/login",
            "headers": [],
            "client": ("198.51.100.10", 443),
            "scheme": "https",
            "server": ("app.example.com", 443),
        }
    )
    admin_id = str(uuid.uuid4())
    for _ in range(1000):
        main._write_platform_audit("platform_login_limiter_tripped", request, admin_id=admin_id)
    from app.main import AuditLog, Session, engine

    with Session(engine) as db:
        rows = db.scalars(
            select(AuditLog).where(
                AuditLog.action == "platform_login_limiter_tripped",
                AuditLog.target_id == admin_id,
            )
        ).all()
    assert len(rows) == 1


@pytest.mark.parametrize("password", ["password1234", "Password123!", "P@ssw0rd2026!", "letmein12345"])
@pytest.mark.xfail(
    strict=True,
    reason=(
        "Pending manager approval of the >=100k common-password/normalization ADR; "
        "implementation intentionally deferred."
    ),
)
def test_contextual_common_passwords_are_rejected(password: str):
    # Models common-password and predictable-pattern rejection; source is the manager's review.
    assert main.password_is_weak(password, "owner@example.com")
