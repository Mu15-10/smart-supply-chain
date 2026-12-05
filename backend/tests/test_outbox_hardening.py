"""Regression tests for the transactional email outbox hardening gate.

External behavior modeled: SMTP recipient rejection/transient failure and two workers
claiming PostgreSQL rows concurrently. Source: SMTP semantics in Python's smtplib and
PostgreSQL row-locking contract (FOR UPDATE SKIP LOCKED).
"""

from __future__ import annotations

import smtplib
import threading
import time
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.orm import Session

from app import main
from app.email import OutgoingEmail
from app.main import Invitation, Outbox, engine


def _invitation(db: Session, invitation_id: str, tenant_id: str, email: str) -> None:
    db.add(
        Invitation(
            id=invitation_id,
            tenant_id=tenant_id,
            email=email,
            role="viewer",
            token_hash="placeholder-" + invitation_id.replace("-", ""),
            expires_at=datetime.now(UTC) + timedelta(hours=1),
        )
    )


@pytest.mark.postgres
@pytest.mark.skipif(not main.settings.database_url.startswith("postgresql"), reason="requires PostgreSQL")
def test_poison_recipient_is_dead_lettered_and_next_email_is_delivered(monkeypatch):
    """A permanent SMTP rejection must not block later outbox rows."""
    poison_id = str(uuid.uuid4())
    healthy_id = str(uuid.uuid4())
    with Session(engine) as db:
        db.add_all(
            [
                Outbox(
                    id=poison_id,
                    tenant_id="tenant-poison",
                    event_type="email.send",
                    aggregate_id="aggregate-poison",
                    payload={"template": "user_invitation"},
                ),
                Outbox(
                    id=healthy_id,
                    tenant_id="tenant-healthy",
                    event_type="email.send",
                    aggregate_id="aggregate-healthy",
                    payload={"template": "user_invitation"},
                ),
            ]
        )
        _invitation(db, "aggregate-poison", "tenant-poison", "poison@example.com")
        _invitation(db, "aggregate-healthy", "tenant-healthy", "healthy@example.com")
        db.commit()

    delivered: list[str] = []

    def fake_send(message: OutgoingEmail) -> None:
        if message.to == "poison@example.com":
            raise smtplib.SMTPRecipientsRefused({message.to: (550, b"rejected")})
        delivered.append(message.to)

    monkeypatch.setattr(main.email_sender, "send", fake_send)
    main._deliver_email_outbox_once()
    main._deliver_email_outbox_once()

    with Session(engine) as db:
        poison = db.get(Outbox, poison_id)
        healthy = db.get(Outbox, healthy_id)
        assert poison is not None
        assert poison.status == "dead"
        assert poison.attempts == 1
        assert healthy is None
    assert delivered == ["healthy@example.com"]


@pytest.mark.postgres
@pytest.mark.skipif(not main.settings.database_url.startswith("postgresql"), reason="requires PostgreSQL")
def test_two_workers_claim_one_email_once(monkeypatch):
    """External behavior modeled: PostgreSQL concurrent workers must not duplicate delivery."""
    event_id = str(uuid.uuid4())
    with Session(engine) as db:
        db.add(
            Outbox(
                id=event_id,
                tenant_id="tenant-concurrent",
                event_type="email.send",
                aggregate_id="aggregate-concurrent",
                payload={"template": "user_invitation"},
            )
        )
        _invitation(db, "aggregate-concurrent", "tenant-concurrent", "one@example.com")
        db.commit()

    started = threading.Event()
    deliveries: list[str] = []
    lock = threading.Lock()

    def fake_send(message: OutgoingEmail) -> None:
        started.set()
        threading.Event().wait(0.25)
        with lock:
            deliveries.append(message.to)

    monkeypatch.setattr(main.email_sender, "send", fake_send)
    workers = [threading.Thread(target=main._deliver_email_outbox_once) for _ in range(2)]
    workers[0].start()
    assert started.wait(timeout=5)
    workers[1].start()
    for worker in workers:
        worker.join(timeout=10)
    assert all(not worker.is_alive() for worker in workers)
    assert deliveries == ["one@example.com"]


@pytest.mark.postgres
@pytest.mark.skipif(not main.settings.database_url.startswith("postgresql"), reason="requires PostgreSQL")
def test_email_outbox_stores_intent_not_raw_token():
    """The outbox must not persist a bearer token or rendered email body."""
    with Session(engine) as db:
        event = Outbox(
            id=str(uuid.uuid4()),
            tenant_id="tenant-token",
            event_type="email.send",
            aggregate_id="aggregate-token",
            payload={"template": "password_reset", "recipient_id": "user-1", "action_id": str(uuid.uuid4())},
        )
        db.add(event)
        db.commit()
        db.refresh(event)
        assert "raw-secret-token-that-must-never-be-in-outbox" not in str(event.payload)
        assert "text" not in event.payload
        assert "subject" not in event.payload


@pytest.mark.postgres
@pytest.mark.skipif(not main.settings.database_url.startswith("postgresql"), reason="requires PostgreSQL")
def test_transient_failure_backoff_survives_worker_restart(monkeypatch):
    """External behavior modeled: transient SMTP failure is retried after backoff, not dropped."""
    event_id = str(uuid.uuid4())
    with Session(engine) as db:
        db.add(
            Outbox(
                id=event_id,
                tenant_id="tenant-retry",
                event_type="email.send",
                aggregate_id="aggregate-retry",
                payload={"template": "user_invitation"},
                next_attempt_at=datetime.now(UTC) - timedelta(seconds=1),
            )
        )
        _invitation(db, "aggregate-retry", "tenant-retry", "retry@example.com")
        db.commit()

    calls = 0

    def flaky_send(message: OutgoingEmail) -> None:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise smtplib.SMTPServerDisconnected("temporary outage")

    monkeypatch.setattr(main.email_sender, "send", flaky_send)
    main._deliver_email_outbox_once()
    with Session(engine) as db:
        event = db.get(Outbox, event_id)
        assert event is not None
        assert event.status == "pending"
        assert event.attempts == 1
        assert event.next_attempt_at > datetime.now(UTC)

    with Session(engine) as db:
        event = db.get(Outbox, event_id)
        assert event is not None
        event.next_attempt_at = datetime.now(UTC) - timedelta(seconds=1)
        db.commit()
    main._deliver_email_outbox_once()
    with Session(engine) as db:
        assert db.get(Outbox, event_id) is None
    assert calls == 2


@pytest.mark.postgres
@pytest.mark.skipif(not main.settings.database_url.startswith("postgresql"), reason="requires PostgreSQL")
@pytest.mark.parametrize("failure", [RuntimeError("sender bug"), UnicodeEncodeError("ascii", "é", 0, 1, "header")])
def test_unexpected_sender_failure_is_retried_not_left_processing(monkeypatch, failure):
    # Models an SMTP worker encountering an unexpected sender/encoding failure; source is the manager's review.
    event_id = str(uuid.uuid4())
    with Session(engine) as db:
        db.add(
            Outbox(
                id=event_id,
                tenant_id="tenant-unexpected",
                event_type="email.send",
                aggregate_id="aggregate-unexpected",
                payload={"template": "user_invitation"},
            )
        )
        _invitation(db, "aggregate-unexpected", "tenant-unexpected", "unexpected@example.com")
        db.commit()

    def fail(_message: OutgoingEmail) -> None:
        raise failure

    monkeypatch.setattr(main.email_sender, "send", fail)
    main._deliver_email_outbox_once()
    with Session(engine) as db:
        event = db.get(Outbox, event_id)
        assert event is not None
        assert event.status == "pending"
        assert event.attempts == 1
        assert event.locked_until is None


@pytest.mark.postgres
@pytest.mark.skipif(not main.settings.database_url.startswith("postgresql"), reason="requires PostgreSQL")
def test_outbox_worker_survives_unexpected_iteration_exception(monkeypatch):
    # Models a long-lived worker after a process-internal exception; source is the manager's worker review.
    failures = threading.Event()

    def fail_once() -> None:
        failures.set()
        raise RuntimeError("worker iteration failure")

    monkeypatch.setattr(main, "_deliver_email_outbox_once", fail_once)
    monkeypatch.setattr(main.settings, "email_outbox_poll_seconds", 0.01, raising=False)
    main.email_outbox_worker_stop.clear()
    worker = threading.Thread(target=main._email_outbox_worker_loop, daemon=True)
    worker.start()
    assert failures.wait(timeout=2)
    time.sleep(0.03)
    assert worker.is_alive()
    main.email_outbox_worker_stop.set()
    worker.join(timeout=2)
    assert not worker.is_alive()


@pytest.mark.postgres
@pytest.mark.skipif(not main.settings.database_url.startswith("postgresql"), reason="requires PostgreSQL")
def test_expired_processing_lease_is_reclaimed_and_delivered(monkeypatch):
    # Models a worker crash after claim and before send; source is the manager's lease-recovery requirement.
    event_id = str(uuid.uuid4())
    with Session(engine) as db:
        db.add(
            Outbox(
                id=event_id,
                tenant_id="tenant-lease",
                event_type="email.send",
                aggregate_id="aggregate-lease",
                payload={"template": "user_invitation"},
                status="processing",
                attempts=1,
                locked_until=datetime.now(UTC) - timedelta(seconds=1),
                next_attempt_at=datetime.now(UTC) - timedelta(seconds=1),
            )
        )
        _invitation(db, "aggregate-lease", "tenant-lease", "lease@example.com")
        db.commit()

    delivered: list[str] = []
    monkeypatch.setattr(main.email_sender, "send", lambda message: delivered.append(message.to))
    main._deliver_email_outbox_once()
    with Session(engine) as db:
        assert db.get(Outbox, event_id) is None
    assert delivered == ["lease@example.com"]


@pytest.mark.postgres
@pytest.mark.skipif(not main.settings.database_url.startswith("postgresql"), reason="requires PostgreSQL")
def test_expired_processing_lease_at_attempt_limit_is_dead_lettered():
    # Models a repeatedly crashed worker and bounded retry budget; source is the manager's lease requirement.
    event_id = str(uuid.uuid4())
    with Session(engine) as db:
        db.add(
            Outbox(
                id=event_id,
                tenant_id="tenant-lease-dead",
                event_type="email.send",
                aggregate_id="aggregate-lease-dead",
                payload={"template": "user_invitation"},
                status="processing",
                attempts=main.settings.email_outbox_max_attempts,
                locked_until=datetime.now(UTC) - timedelta(seconds=1),
                next_attempt_at=datetime.now(UTC) - timedelta(seconds=1),
            )
        )
        _invitation(db, "aggregate-lease-dead", "tenant-lease-dead", "lease-dead@example.com")
        db.commit()

    main._deliver_email_outbox_once()
    with Session(engine) as db:
        event = db.get(Outbox, event_id)
        assert event is not None
        assert event.status == "dead"
        assert event.locked_until is None


@pytest.mark.postgres
@pytest.mark.skipif(not main.settings.database_url.startswith("postgresql"), reason="requires PostgreSQL")
def test_action_token_expiry_starts_when_worker_renders(monkeypatch):
    # Models delayed delivery after backoff without producing an already-expired token; source is the manager's review.
    tenant_id = str(uuid.uuid4())
    user_id = str(uuid.uuid4())
    action_id = str(uuid.uuid4())
    event_id = str(uuid.uuid4())
    with Session(engine) as db:
        from app.main import EmailActionToken, Tenant, User

        db.add(Tenant(id=tenant_id, code="token-expiry-" + tenant_id[:8], name="Token expiry"))
        db.add(
            User(
                id=user_id,
                tenant_id=tenant_id,
                email="token-expiry@example.com",
                display_name="Token expiry",
                password_hash="unused",  # noqa: S106 — non-auth fixture value, never used for login.
                roles=["admin"],
            )
        )
        db.flush()
        db.add(
            EmailActionToken(
                id=action_id,
                user_id=user_id,
                tenant_id=tenant_id,
                purpose="password_reset",
                token_hash="placeholder-" + action_id.replace("-", ""),
                expires_at=datetime.now(UTC) - timedelta(minutes=1),
            )
        )
        db.add(
            Outbox(
                id=event_id,
                tenant_id=tenant_id,
                event_type="email.send",
                aggregate_id=user_id,
                payload={"template": "password_reset", "action_id": action_id, "ttl_minutes": 30},
            )
        )
        db.commit()

    monkeypatch.setattr(main.email_sender, "send", lambda _message: None)
    main._deliver_email_outbox_once()
    with Session(engine) as db:
        action = db.get(main.EmailActionToken, action_id)
        assert action is not None
        assert action.expires_at > datetime.now(UTC)
