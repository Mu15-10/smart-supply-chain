from __future__ import annotations

import ipaddress
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import DBAPIError
from starlette.requests import Request

import app.main as main
from app.main import AuditLog, Session, engine, write_audit

pytestmark = pytest.mark.postgres


def _request() -> Request:
    request = Request(
        {
            "type": "http",
            "method": "POST",
            "path": "/auth/login",
            "headers": [(b"x-forwarded-for", b"192.0.2.44, 10.1.1.1"), (b"x-request-id", b"audit-test-1")],
            "client": ("10.1.1.1", 443),
            "scheme": "https",
            "server": ("test", 443),
        }
    )
    request.state.request_id = "audit-test-1"
    return request


def test_audit_fields_hash_subject_and_normalize_ip(monkeypatch: pytest.MonkeyPatch) -> None:
    # Models a trusted reverse proxy adding XFF; source: ADR-001 and ADR-003.
    monkeypatch.setattr(main, "TRUSTED_PROXY_NETWORKS", (ipaddress.ip_network("10.0.0.0/8"),))
    request = _request()
    with Session(engine) as db:
        write_audit(
            db,
            "login_failed",
            request=request,
            subject_email="Missing.User@example.com",
            details={"result": "failed"},
        )
        db.commit()
        row = db.scalars(
            select(AuditLog).where(AuditLog.action == "login_failed").order_by(AuditLog.occurred_at.desc())
        ).first()

    assert row is not None
    assert row.actor_user_id is None
    assert row.subject_hash
    assert "@" not in (row.subject_hash or "")
    assert row.ip_prefix == "192.0.2.0/24"
    assert row.ip_hash and len(row.ip_hash) == 64
    assert row.ip_key_id == main.settings.audit_ip_key_id
    assert row.request_id == "audit-test-1"


def test_audit_details_reject_secrets_before_insert() -> None:
    # Models the ADR-003 no-secrets contract; source: OWASP Logging guidance cited by ADR-003.
    with Session(engine) as db:
        with pytest.raises(ValueError, match="AUDIT_DETAILS"):
            write_audit(db, "login_succeeded", details={"password": "not-stored"})
        db.rollback()


def test_audit_state_change_write_failure_is_transactional() -> None:
    # Models same-transaction state change semantics; source: ADR-003 transactionality decision.
    marker = f"audit-tx-{datetime.now(UTC).timestamp()}"
    with Session(engine) as db:
        row = AuditLog(
            id=marker,
            actor_type="system",
            action="login_succeeded",
            details={"result": "success"},
        )
        db.add(row)
        db.flush()
        db.rollback()
        assert db.scalar(select(AuditLog).where(AuditLog.id == marker)) is None


def test_audit_log_rejects_update_delete_and_truncate() -> None:
    # Models a non-bypass application role attempting mutation; source: ADR-003 DB protection decision.
    marker = f"audit-protection-{datetime.now(UTC).timestamp()}"
    with Session(engine) as db:
        db.add(
            AuditLog(
                id=marker,
                actor_type="system",
                action="login_succeeded",
                details={"result": "success"},
            )
        )
        db.commit()

    with engine.begin() as connection:
        with pytest.raises(DBAPIError):
            connection.execute(text("UPDATE audit_log SET action = 'tampered' WHERE id = :id"), {"id": marker})

    with engine.begin() as connection:
        with pytest.raises(DBAPIError):
            connection.execute(text("DELETE FROM audit_log WHERE id = :id"), {"id": marker})

    with engine.begin() as connection:
        with pytest.raises(DBAPIError):
            connection.execute(text("TRUNCATE audit_log"))


def test_nonexistent_login_subjects_are_counters_not_audit_rows() -> None:
    # Models a distributed password-spraying attack over nonexistent accounts;
    # source: manager's pre-auth aggregation requirement.
    from app.main import write_pre_auth_audit

    request = _request()
    request.state.request_id = f"missing-aggregation-{uuid.uuid4().hex}"
    with Session(engine) as db:
        before = db.scalar(
            select(AuditLog.id).where(
                AuditLog.action == "login_failed", AuditLog.request_id == request.state.request_id
            )
        )
    assert before is None
    for index in range(500):
        write_pre_auth_audit(
            "login_failed",
            request=request,
            subject_email=f"missing-{index}@example.com",
            target_id=None,
        )
    with Session(engine) as db:
        rows = db.scalars(
            select(AuditLog).where(AuditLog.action == "login_failed", AuditLog.request_id == request.state.request_id)
        ).all()
    assert rows == []


def test_existing_user_login_audit_is_one_row_per_user_and_ip_per_minute(monkeypatch: pytest.MonkeyPatch) -> None:
    # Models repeated failures for one known user from one prefix; source: manager's aggregation requirement.
    from app.main import write_pre_auth_audit

    monkeypatch.setattr(main, "TRUSTED_PROXY_NETWORKS", (ipaddress.ip_network("10.0.0.0/8"),))
    request = _request()
    main.rds.flushdb()
    request.state.request_id = f"known-user-aggregation-{uuid.uuid4().hex}"
    for _ in range(3):
        write_pre_auth_audit("login_failed", request=request, target_id="known-user-1")
    with Session(engine) as db:
        rows = db.scalars(
            select(AuditLog).where(AuditLog.action == "login_failed", AuditLog.request_id == request.state.request_id)
        ).all()
    assert len(rows) == 1


def test_pre_auth_audit_global_row_cap_and_summary(monkeypatch: pytest.MonkeyPatch) -> None:
    # Models a high-cardinality known-user attack; source: manager's configurable cap requirement.
    from app.main import write_pre_auth_audit

    monkeypatch.setattr(main.settings, "preauth_audit_max_rows_per_minute", 2)
    main.rds.flushdb()
    request = _request()
    marker = f"cap-{uuid.uuid4().hex}-"
    for index in range(10):
        request.state.request_id = f"{marker}{index}"
        write_pre_auth_audit("login_failed", request=request, target_id=f"known-user-{index}")
    with Session(engine) as db:
        rows = db.scalars(
            select(AuditLog).where(AuditLog.action == "login_failed", AuditLog.request_id.like(f"{marker}%"))
        ).all()
        summaries = db.scalars(select(AuditLog).where(AuditLog.action == "preauth_events_dropped")).all()
    assert len(rows) <= 2
    assert summaries
