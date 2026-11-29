# Phase 1-d-a Report — Password Hardening and Account Security

- **Status:** Implementation complete; awaiting manager acceptance
- **Scope:** Argon2id password handling, legacy-hash upgrade, DB-sourced token versioning, account-security routes, append-only audit logging, and their policy/test coverage
- **Commits:** `97f8267` (audit migration/ADR implementation), `c236482` (audit writers, route policy, and tests)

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

`users.token_version` and `users.is_active` are added by migration `003_auth_versioning`. Access tokens carry the `tv` claim. PostgreSQL is the sole source of truth for the version on every authenticated request; Redis is not used for token-version comparison. Security changes bump the version, revoke the user's refresh-token family, and emit the existing outbox security event. Covered invalidation events are password change, role change, account disablement, and logout-all.

The new routes are:

- `POST /auth/change-password`
- `POST /auth/logout-all`
- `GET /users`
- `PATCH /users/{user_id}`
- `POST /auth/invitations/{invitation_id}/cancel`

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
18 passed in 13.90s
```

The focused suite is `backend/tests/test_phase1d_a_security.py`. It covers legacy upgrade, corrupted hashes, dummy-hash timing behavior, concurrent hashing, password-change invalidation, role-change invalidation, account disablement, production Redis fail-closed behavior, and cross-tenant user-management isolation.

The complete backend suite also ran against PostgreSQL and Redis and printed the PostgreSQL dialect:

```text
[test-bootstrap] database dialect: postgresql
194 passed in 82.75s (0:01:22)
```

The PostgreSQL migration proof completed `downgrade 003_auth_versioning -> upgrade head -> alembic check`, ending with `No new upgrade operations detected.` A separate SQLite proof completed `upgrade head -> alembic check -> downgrade 003_auth_versioning -> upgrade head`; PostgreSQL-only REVOKE and trigger statements are guarded by dialect.

## Audit-log implementation

ADR-003 is **Approved**. Migration `004_audit_log` creates the composite primary key `(id, occurred_at)`, database-generated UTC time, tenant/actor fields, IP prefix/HMAC fields, pseudonymous subject hash, request ID, and allow-listed JSON details. PostgreSQL installs row-level UPDATE/DELETE and statement-level TRUNCATE rejection triggers and revokes those mutations from `PUBLIC`; SQLite skips PostgreSQL-specific controls while preserving the schema for local tests.

Writers now cover successful and failed login, password change, role change, account disablement, logout-all, refresh-token reuse, invitation creation, and invitation cancellation. State-change audit rows are added to the same SQLAlchemy transaction; pre-auth events use an independent transaction and a Redis-backed one-per-minute aggregation key. `subject_hash` is emitted only for a nonexistent failed-login account and is separate from limiter keys. Audit tests cover secrets, IP prefix/HMAC/key ID, request ID, append-only mutation rejection, and transaction rollback behavior.

The append-only mutation test ran as the non-superuser `supply_ci` role and verified UPDATE, DELETE, and TRUNCATE rejection. A separate non-owner/non-superuser role proof remains **not verified** in this sandbox: `supply_ci` owns the test tables and has `rolcreaterole=false`, so creating the dedicated role required by ADR-003 was not possible without an administrator credential. CI/deployment must run that proof with a dedicated owner and application role before production approval.

## Known constraints

The email address remains globally unique by the current product decision. The process-local benchmark and in-memory counters are not multi-worker production observability. Audit retention/partition cleanup is deferred to phase 5. No 1-d-b work should begin before manager acceptance of this report.

## References

[1]: https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html "OWASP Password Storage Cheat Sheet"
[2]: https://argon2-cffi.readthedocs.io/en/stable/parameters.html "argon2-cffi Parameters"
