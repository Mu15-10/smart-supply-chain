from __future__ import annotations

import os
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Lock

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event

from app import main

pytestmark = [pytest.mark.postgres, pytest.mark.slow]


def test_login_hashing_does_not_hold_single_pool_connection(monkeypatch: pytest.MonkeyPatch) -> None:
    # Models a one-connection PostgreSQL pool under concurrent login work; source: manager's
    # deterministic pool-exhaustion reproduction and ADR-005 capacity boundary.
    database_url = os.environ["TEST_DATABASE_URL"]
    small_engine = create_engine(
        database_url,
        pool_size=1,
        max_overflow=0,
        pool_timeout=0.1,
        pool_pre_ping=True,
    )
    active = 0
    max_active = 0
    lock = Lock()

    def checkout(*_args):
        nonlocal active, max_active
        with lock:
            active += 1
            max_active = max(max_active, active)

    def checkin(*_args):
        nonlocal active
        with lock:
            active -= 1

    event.listen(small_engine, "checkout", checkout)
    event.listen(small_engine, "checkin", checkin)
    monkeypatch.setattr(main, "engine", small_engine)

    def slow_invalid(_value: str, _encoded: str) -> tuple[bool, bool]:
        time.sleep(0.3)
        return False, False

    monkeypatch.setattr(main, "_verify_password", slow_invalid)
    client = TestClient(main.app)
    with ThreadPoolExecutor(max_workers=2) as pool:
        responses = list(
            pool.map(
                lambda index: client.post(
                    "/auth/login",
                    json={"email": f"pool-{index}@example.com", "password": "wrong-password"},
                ),
                range(2),
            )
        )

    assert [response.status_code for response in responses] == [401, 401]
    assert max_active <= 1
    small_engine.dispose()
