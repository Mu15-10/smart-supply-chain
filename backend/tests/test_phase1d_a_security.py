from __future__ import annotations

import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, update
from sqlalchemy.orm import Session

from app import main
from app.main import User, _verify_password, engine

client = TestClient(main.app)
PASSWORD = "Madar!Secure2026"  # noqa: S105 — deterministic test credential


def _register(prefix: str) -> tuple[str, dict]:
    suffix = uuid.uuid4().hex[:10]
    email = f"{prefix}-{suffix}@example.com"
    response = client.post(
        "/auth/register",
        json={
            "email": email,
            "password": PASSWORD,
            "display_name": prefix,
            "tenant_code": f"{prefix}-{suffix}",
            "tenant_name": prefix,
        },
    )
    assert response.status_code == 201, response.text
    return email, response.json()["data"]


def _login(email: str, password: str = PASSWORD) -> dict:
    response = client.post("/auth/login", json={"email": email, "password": password})
    assert response.status_code == 200, response.text
    return response.json()


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _register_admin_pair(prefix: str) -> tuple[dict, dict, dict, dict]:
    first_email, first_data = _register(f"{prefix}-a")
    first = _login(first_email)
    second_email = f"{prefix}-b-{uuid.uuid4().hex[:10]}@example.com"
    invitation = client.post(
        "/auth/invitations",
        headers=_auth(first["access_token"]),
        json={"email": second_email, "role": "admin"},
    )
    assert invitation.status_code == 201, invitation.text
    accepted = client.post(
        "/auth/accept-invitation",
        json={"token": invitation.json()["data"]["token"], "password": PASSWORD, "display_name": "admin-b"},
    )
    assert accepted.status_code == 201, accepted.text
    second = _login(second_email)
    return first_data, first, accepted.json()["data"], second


def test_legacy_pbkdf2_hash_is_upgraded_after_successful_login():
    # Models the pre-1-d database hash format produced by Passlib; the constant is a fixture,
    # not a runtime dependency, and the upgrade contract is the application compatibility promise.
    email, _ = _register("legacy")
    legacy_hash = "$pbkdf2-sha256$29000$kvIeo9R6jxHCOCcE4Lw3Zg$ya/J1XEaxHbvYsGhaisulKtJGGPdOd3.cnmh5e3l2BI"
    with engine.begin() as connection:
        connection.execute(update(User).where(User.email == email).values(password_hash=legacy_hash))
    logged_in = _login(email)
    assert logged_in["access_token"]
    with engine.connect() as connection:
        stored = connection.scalar(select(User.password_hash).where(User.email == email))
    assert stored.startswith("$argon2id$")
    assert _verify_password(PASSWORD, stored)[0]


def test_corrupt_password_hash_is_a_generic_auth_failure_not_http_500():
    # Models corrupted credential storage; expected source is the authentication failure contract.
    email, _ = _register("corrupt-hash")
    with engine.begin() as connection:
        connection.execute(update(User).where(User.email == email).values(password_hash="corrupt"))  # noqa: S106 — deliberate corruption fixture
    response = client.post("/auth/login", json={"email": email, "password": PASSWORD})
    assert response.status_code == 401
    assert response.json()["detail"] == "INVALID_CREDENTIALS"


def test_cancel_invitation_is_tenant_scoped_and_cross_tenant_is_404():
    # Models the HTTP BOLA contract: an authenticated tenant must not discover or mutate
    # another tenant's invitation; source is the manager-approved 1-c isolation matrix.
    owner_email, _ = _register("cancel-owner")
    owner = _login(owner_email)
    invited_email = f"cancel-invitee-{uuid.uuid4().hex[:10]}@example.com"
    created = client.post(
        "/auth/invitations",
        headers=_auth(owner["access_token"]),
        json={"email": invited_email, "role": "viewer"},
    )
    assert created.status_code == 201, created.text
    invitation_id = created.json()["data"]["id"]

    other_email, _ = _register("cancel-other")
    other = _login(other_email)
    cross_tenant = client.post(
        f"/auth/invitations/{invitation_id}/cancel",
        headers=_auth(other["access_token"]),
    )
    assert cross_tenant.status_code == 404
    assert cross_tenant.json()["detail"] == "RESOURCE_NOT_FOUND"

    cancelled = client.post(
        f"/auth/invitations/{invitation_id}/cancel",
        headers=_auth(owner["access_token"]),
    )
    assert cancelled.status_code == 200, cancelled.text
    assert cancelled.json()["data"]["cancelled"] is True


def test_nonexistent_user_password_work_uses_the_same_dummy_hash_profile():
    # Models an attacker comparing login timings; source is OWASP Authentication Cheat Sheet guidance
    # to hash even when the account does not exist and avoid a quick-exit discrepancy factor.
    start = time.perf_counter()
    for _ in range(3):
        assert not _verify_password("wrong-password", main.DUMMY_PASSWORD_HASH)[0]
    missing_seconds = time.perf_counter() - start
    real_hash = main._argon2_hash("different-password")
    start = time.perf_counter()
    for _ in range(3):
        assert not _verify_password("wrong-password", real_hash)[0]
    existing_seconds = time.perf_counter() - start
    assert missing_seconds > 0
    assert existing_seconds > 0
    assert max(missing_seconds, existing_seconds) / min(missing_seconds, existing_seconds) < 4


def test_fifty_concurrent_hashes_are_bounded_by_the_password_semaphore():
    # Models 50 concurrent hashes; source is the manager's semaphore contract.
    # It asserts bounded in-flight work, not wall-clock throughput on a 1-vCPU runner.
    main.PASSWORD_HASH_MAX_IN_FLIGHT = 0

    def hash_or_busy(_):
        try:
            return main._argon2_hash(PASSWORD)
        except main.PasswordHashBusy:
            return None

    with ThreadPoolExecutor(max_workers=50) as pool:
        results = list(pool.map(hash_or_busy, range(50)))
    assert len(results) == 50
    assert all(value is None or value.startswith("$argon2id$") for value in results)
    assert main.PASSWORD_HASH_MAX_IN_FLIGHT <= main.settings.password_hash_concurrency
    assert main.PASSWORD_HASH_IN_FLIGHT == 0


def test_hash_capacity_timeout_is_explicitly_busy():
    # Models the bounded hashing worker being saturated; source is the manager's AUTH_BUSY
    # requirement to avoid waiting indefinitely in the shared request executor.
    class BusySemaphore:
        def acquire(self, timeout: float) -> bool:
            return False

        def release(self) -> None:
            raise AssertionError("release must not run when acquire fails")

    original = main.password_hash_semaphore
    main.password_hash_semaphore = BusySemaphore()
    try:
        with pytest.raises(main.PasswordHashBusy):
            main._argon2_hash(PASSWORD)
    finally:
        main.password_hash_semaphore = original


def test_login_hash_saturation_returns_auth_busy(monkeypatch: pytest.MonkeyPatch):
    # Models the password worker pool refusing another login; source is the requested
    # bounded-capacity HTTP contract, including Retry-After for clients.
    email, _ = _register("busy-login")

    def busy_verify(_value: str, _encoded: str) -> tuple[bool, bool]:
        raise main.PasswordHashBusy

    monkeypatch.setattr(main, "_verify_password", busy_verify)
    response = client.post("/auth/login", json={"email": email, "password": PASSWORD})
    assert response.status_code == 503
    assert response.json()["detail"] == "AUTH_BUSY"
    assert response.headers["retry-after"] == "1"


def test_distributed_failed_logins_do_not_block_a_clean_valid_login(monkeypatch: pytest.MonkeyPatch):
    # Models 220 distinct source IPs exhausting only per-IP/account budgets; source: ADR-005.
    if main.rds is None:
        pytest.skip("Redis is required to model distributed login attempts")
    main.rds.flushdb()
    email, _ = _register("clean-after-distributed-flood")
    monkeypatch.setattr(main, "get_client_ip", lambda request: request.headers.get("x-forwarded-for", "127.0.0.1"))
    for index in range(220):
        response = client.post(
            "/auth/login",
            headers={"X-Forwarded-For": f"198.51.100.{(index % 250) + 1}"},
            json={"email": f"unknown-{index}@example.com", "password": "wrong-password"},
        )
        assert response.status_code in {401, 503}
    valid = client.post(
        "/auth/login",
        headers={"X-Forwarded-For": "203.0.113.10"},
        json={"email": email, "password": PASSWORD},
    )
    assert valid.status_code == 200, valid.text


def test_change_password_rejects_reusing_the_current_password():
    # Models a real password-change request; source is the manager's explicit credential policy.
    email, _ = _register("same-password")
    tokens = _login(email)
    response = client.post(
        "/auth/change-password",
        headers=_auth(tokens["access_token"]),
        json={"current_password": PASSWORD, "new_password": PASSWORD},
    )
    assert response.status_code == 422
    assert response.json()["detail"] == "NEW_PASSWORD_MUST_DIFFER"


def test_password_change_bumps_tv_and_revokes_old_access_and_refresh():
    # Models a real password-change request and JWT/refresh invalidation contract.
    email, _ = _register("change-password")
    tokens = _login(email)
    changed = client.post(
        "/auth/change-password",
        headers=_auth(tokens["access_token"]),
        json={"current_password": PASSWORD, "new_password": "Madar!NewSecure2026"},
    )
    assert changed.status_code == 200, changed.text
    assert client.get("/suppliers", headers=_auth(tokens["access_token"])).status_code == 401
    assert client.post("/auth/refresh", json={"refresh_token": tokens["refresh_token"]}).status_code == 401
    assert client.post("/auth/login", json={"email": email, "password": "Madar!NewSecure2026"}).status_code == 200


def test_role_change_bumps_tv_and_new_role_is_in_new_jwt():
    # Models the invitation -> login -> admin role change lifecycle using real HTTP requests.
    suffix = uuid.uuid4().hex[:10]
    admin_email = f"role-admin-{suffix}@example.com"
    assert (
        client.post(
            "/auth/register",
            json={
                "email": admin_email,
                "password": PASSWORD,
                "display_name": "admin",
                "tenant_code": f"role-{suffix}",
                "tenant_name": "role tenant",
            },
        ).status_code
        == 201
    )
    admin = _login(admin_email)
    viewer_email = f"viewer-{suffix}@example.com"
    invitation = client.post(
        "/auth/invitations",
        headers=_auth(admin["access_token"]),
        json={"email": viewer_email, "role": "viewer"},
    )
    assert invitation.status_code == 201
    accepted = client.post(
        "/auth/accept-invitation",
        json={"token": invitation.json()["data"]["token"], "password": PASSWORD, "display_name": "viewer"},
    )
    assert accepted.status_code == 201
    viewer = _login(viewer_email)
    users = client.get("/users", headers=_auth(admin["access_token"]))
    assert users.status_code == 200
    viewer_id = accepted.json()["data"]["id"]
    changed = client.patch(f"/users/{viewer_id}", headers=_auth(admin["access_token"]), json={"role": "inventory"})
    assert changed.status_code == 200, changed.text
    assert client.get("/inventory", headers=_auth(viewer["access_token"])).status_code == 401
    new_viewer = _login(viewer_email)
    assert new_viewer["roles"] == ["inventory"]
    assert client.get("/inventory", headers=_auth(new_viewer["access_token"])).status_code == 200


def test_disabling_account_stops_access_and_refresh():
    # Models an admin disabling an invited member; account disablement is a version-bump event.
    suffix = uuid.uuid4().hex[:10]
    admin_email, _ = _register("disable-admin")
    admin = _login(admin_email)
    member_email = f"disable-member-{suffix}@example.com"
    invite = client.post(
        "/auth/invitations", headers=_auth(admin["access_token"]), json={"email": member_email, "role": "viewer"}
    )
    assert invite.status_code == 201
    accepted = client.post(
        "/auth/accept-invitation",
        json={"token": invite.json()["data"]["token"], "password": PASSWORD, "display_name": "member"},
    )
    member = _login(member_email)
    disabled = client.patch(
        f"/users/{accepted.json()['data']['id']}",
        headers=_auth(admin["access_token"]),
        json={"is_active": False},
    )
    assert disabled.status_code == 200
    assert client.get("/inventory", headers=_auth(member["access_token"])).status_code == 401
    assert client.post("/auth/refresh", json={"refresh_token": member["refresh_token"]}).status_code == 401


def test_auth_uses_db_token_version_when_redis_is_completely_unavailable(monkeypatch: pytest.MonkeyPatch):
    # Models a complete Redis outage; source is the revised manager decision that PostgreSQL
    # is the source of truth for auth invalidation while Redis remains optional for limiters.
    email, _ = _register("redis-fail-closed")
    tokens = _login(email)
    changed = client.post(
        "/auth/change-password",
        headers=_auth(tokens["access_token"]),
        json={"current_password": PASSWORD, "new_password": "Madar!RedisDown2026"},
    )
    assert changed.status_code == 200, changed.text
    assert client.post("/auth/login", json={"email": email, "password": "Madar!RedisDown2026"}).status_code == 200
    monkeypatch.setattr(main, "ENVIRONMENT", "production")
    monkeypatch.setattr(main, "rds", None)
    monkeypatch.setattr(
        main,
        "_token_version_key",
        lambda _user_id: pytest.fail("auth must not read auth-token-version from Redis"),
        raising=False,
    )
    old_access = client.get("/suppliers", headers=_auth(tokens["access_token"]))
    assert old_access.status_code == 401, old_access.text


def test_patch_user_is_tenant_scoped_and_unknown_cross_tenant_is_404():
    # Models a BOLA attempt against user administration; source is the phase-1-c isolation contract.
    admin_email, _ = _register("bola-user-admin")
    admin = _login(admin_email)
    other_email, other = _register("bola-user-other")
    response = client.patch(f"/users/{other['id']}", headers=_auth(admin["access_token"]), json={"role": "viewer"})
    assert response.status_code == 404
    assert "email" not in response.text
    assert client.post("/auth/login", json={"email": other_email, "password": PASSWORD}).status_code == 200


def test_list_users_is_tenant_scoped_and_hides_other_ids_emails():
    # Models a real cross-tenant collection read; source is the manager's BOLA requirement
    # that ids, emails, and counts from another tenant are not exposed.
    own_email, own_data = _register("list-users-own")
    own = _login(own_email)
    other_email, other = _register("list-users-other")
    response = client.get("/users", headers=_auth(own["access_token"]))
    assert response.status_code == 200, response.text
    body = response.json()["data"]
    assert body
    assert all(user["tenant_id"] == own_data["tenant_id"] for user in body)
    assert own_email in response.text
    assert other_email not in response.text
    assert other["id"] not in {user["id"] for user in body}


@pytest.mark.postgres
def test_last_admin_cannot_be_removed_by_concurrent_role_changes():
    # Models two real PostgreSQL requests racing in the same tenant; source is the manager's
    # last-admin invariant and PostgreSQL transaction-locking semantics.
    first_data, first, second_data, second = _register_admin_pair(f"race-admin-{uuid.uuid4().hex[:10]}")
    first_id = first_data["id"]
    second_id = second_data["id"]
    gate = Barrier(2)

    def demote(token: str, target_id: str) -> int:
        gate.wait(timeout=10)
        return client.patch(f"/users/{target_id}", headers=_auth(token), json={"role": "viewer"}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                lambda pair: demote(*pair),
                ((first["access_token"], second_id), (second["access_token"], first_id)),
            )
        )
    assert sorted(results) == [200, 409]
    with Session(engine) as db:
        admins = db.scalars(select(User).where(User.tenant_id == first_data["tenant_id"])).all()
        assert sum(user.is_active and "admin" in user.roles for user in admins) >= 1


@pytest.mark.postgres
def test_last_admin_role_and_disable_changes_are_rejected():
    # Models the two administrative mutations through real HTTP; source is the tenant
    # last-admin invariant required by the manager review.
    email, data = _register("single-admin")
    admin = _login(email)
    role_change = client.patch(f"/users/{data['id']}", headers=_auth(admin["access_token"]), json={"role": "viewer"})
    disable = client.patch(f"/users/{data['id']}", headers=_auth(admin["access_token"]), json={"is_active": False})
    assert role_change.status_code == 409
    assert disable.status_code == 409


@pytest.mark.postgres
def test_last_admin_disable_race_preserves_an_admin():
    # Models concurrent account disabling in PostgreSQL; source is PostgreSQL row-lock
    # serialization and the manager's last-admin safety requirement.
    first_data, first, second_data, second = _register_admin_pair(f"disable-race-{uuid.uuid4().hex[:10]}")
    gate = Barrier(2)

    def disable(token: str, target_id: str) -> int:
        gate.wait(timeout=10)
        return client.patch(f"/users/{target_id}", headers=_auth(token), json={"is_active": False}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                lambda pair: disable(*pair),
                ((first["access_token"], second_data["id"]), (second["access_token"], first_data["id"])),
            )
        )
    assert sorted(results) == [200, 409]


@pytest.mark.postgres
def test_last_admin_locks_do_not_cross_tenants():
    # Models two independent tenants changing admins concurrently; source is tenant-row
    # locking, which must serialize within but not mix unrelated tenant state.
    first_a, first_admin, first_b, second_admin = _register_admin_pair(f"tenant-a-{uuid.uuid4().hex[:10]}")
    second_a, third_admin, second_b, fourth_admin = _register_admin_pair(f"tenant-b-{uuid.uuid4().hex[:10]}")
    gate = Barrier(2)

    def demote(token: str, target_id: str) -> int:
        gate.wait(timeout=10)
        return client.patch(f"/users/{target_id}", headers=_auth(token), json={"role": "viewer"}).status_code

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                lambda pair: demote(*pair),
                ((first_admin["access_token"], first_b["id"]), (third_admin["access_token"], second_b["id"])),
            )
        )
    assert sorted(results) == [200, 200]
    assert first_a["tenant_id"] != second_a["tenant_id"]
