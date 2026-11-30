from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

pytestmark = pytest.mark.postgres


def test_audit_role_cannot_mutate_even_with_grant_all() -> None:
    # Models a dedicated application role with GRANT ALL attempting mutation;
    # source: ADR-003 database-trigger requirement.
    url = os.environ.get("AUDIT_ROLE_DATABASE_URL")
    if not url:
        pytest.skip("AUDIT_ROLE_DATABASE_URL is configured only in PostgreSQL CI")
    role_engine = create_engine(url, pool_pre_ping=True)
    marker = str(uuid.uuid4())
    occurred_at = datetime.now(UTC)
    with role_engine.begin() as connection:
        connection.execute(
            text(
                "INSERT INTO audit_log "
                "(id, occurred_at, actor_type, action, details) "
                "VALUES (:id, :occurred_at, 'system', 'role_proof', '{}'::json)"
            ),
            {"id": marker, "occurred_at": occurred_at},
        )

    with role_engine.begin() as connection:
        with pytest.raises(DBAPIError):
            connection.execute(text("UPDATE audit_log SET action = 'tampered' WHERE id = :id"), {"id": marker})
    with role_engine.begin() as connection:
        with pytest.raises(DBAPIError):
            connection.execute(text("DELETE FROM audit_log WHERE id = :id"), {"id": marker})
    with role_engine.begin() as connection:
        with pytest.raises(DBAPIError):
            connection.execute(text("TRUNCATE audit_log"))
    role_engine.dispose()
