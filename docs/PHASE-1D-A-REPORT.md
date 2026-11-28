# Phase 1-d-a Report — Password Hardening and Account Security

- **Status:** Implementation complete; awaiting manager acceptance
- **Scope:** Argon2id password handling, legacy-hash upgrade, token versioning, account-security routes, and their policy/test coverage
- **Out of scope:** Audit-log table, migration, trigger, grants, or production audit-log code. ADR-003 remains **Proposed** and implementation is blocked until separate approval.

## Delivered

### Argon2id

The application now uses `argon2-cffi` with Argon2id and no Passlib runtime dependency. The configured baseline is `memory_cost=19456 KiB`, `time_cost=2`, `parallelism=1`, `hash_len=32`, and `salt_len=16`. The first three values match the current OWASP Password Storage Cheat Sheet minimum baseline ([1]) and are also consistent with the `argon2-cffi` parameter documentation ([2]).

A bounded semaphore limits concurrent hash and verify operations. Existing `$pbkdf2-sha256$...` hashes are verified through a compatibility path and upgraded to Argon2id after a successful login. Malformed legacy or Argon2id hashes produce the generic `401 INVALID_CREDENTIALS` response rather than an internal error. Login timing for a missing account uses a dummy hash created with the same Argon2id profile.

The reusable benchmark is `scripts/benchmark_password_hash.py`. The 50-operation sandbox run used 50 worker threads and a semaphore of 4:

- p50: 289.48 ms
- p95: 490.42 ms
- p99: 513.47 ms
- total elapsed: 522.09 ms
- RSS before/after: 16.74 / 36.72 MiB (delta 19.98 MiB)

These are sandbox measurements, not a production capacity claim. The capacity rule and the result are recorded in `docs/performance.md`; staging hardware must be measured before changing the defaults.

### Token version and account security

`users.token_version` and `users.is_active` are added by migration `003_auth_versioning`. Access tokens carry the `tv` claim. Authentication reads the version from a Redis cache and falls back to PostgreSQL. In production, failure of both stores fails closed with `503 AUTH_TEMPORARILY_UNAVAILABLE`. Security changes bump the version, revoke the user's refresh-token family, and emit the existing outbox security event. Covered invalidation events are password change, role change, account disablement, and logout-all.

The new routes are:

- `POST /auth/change-password`
- `POST /auth/logout-all`
- `GET /users`
- `PATCH /users/{user_id}`

They have central policy entries, hand-written golden entries, HTTP role coverage, tenant-scoped BOLA tests, and mass-assignment tests. User management prevents cross-tenant access, self-role changes, self-disablement, and removal or disabling of the last active tenant administrator.

## Verification evidence

The following completed successfully after the final mypy fixes:

```text
ruff check backend scripts
All checks passed!
ruff format --check backend scripts
26 files already formatted
mypy backend/app --ignore-missing-imports
Success: no issues found in 4 source files
python -m compileall -q backend/app backend/tests scripts
git diff --check
```

The focused security suite ran against real PostgreSQL and Redis configuration and printed the PostgreSQL dialect during bootstrap:

```text
[test-bootstrap] database dialect: postgresql
9 passed in 8.45s
```

The focused suite is `backend/tests/test_phase1d_a_security.py`. It covers legacy upgrade, corrupted hashes, dummy-hash timing behavior, concurrent hashing, password-change invalidation, role-change invalidation, account disablement, production Redis fail-closed behavior, and cross-tenant user-management isolation.

The complete backend suite also ran against PostgreSQL and Redis and printed the PostgreSQL dialect:

```text
[test-bootstrap] database dialect: postgresql
181 passed in 73.09s (0:01:13)
```

The PostgreSQL migration proof completed `upgrade head -> downgrade 002 -> upgrade head -> alembic check`, ending with `No new upgrade operations detected.`

## Audit-log gate

ADR-003 is a design proposal only. It recommends database append-only controls over a hash chain because they provide lower write and operational complexity for the first implementation. No audit-log table, migration, trigger, privilege change, or event writer was added in this unit. Implementation requires explicit manager approval of ADR-003 first.

## Known constraints

The email address remains globally unique by the current product decision. The process-local benchmark and in-memory counters are not multi-worker production observability. Full-suite and CI results must be recorded separately before the unit is finally accepted; no 1-d-b work should begin before acceptance.

## References

[1]: https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html "OWASP Password Storage Cheat Sheet"
[2]: https://argon2-cffi.readthedocs.io/en/stable/parameters.html "argon2-cffi Parameters"
