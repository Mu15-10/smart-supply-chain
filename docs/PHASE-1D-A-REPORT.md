# Phase 1-d-a Report — Password Hardening and Account Security

- **Status:** Implementation complete; awaiting manager acceptance
- **Scope:** Argon2id password handling, legacy-hash upgrade, DB-sourced token versioning, account-security routes, append-only audit logging, tenant-isolation proof, and their policy/test coverage
- **Commits:** `97f8267`, `c236482`, `1da03ed`, `88d2955`, `f0ad3da`, and remediation `8f40669`
- **CI:** [GitHub Actions run 46428092843](https://github.com/Mu15-10/smart-supply-chain/actions/runs/46428092843) — all required jobs successful on `8f406696b3e52ae2fca569774524cc489cbeca13`

## Delivered

### Argon2id

The application uses `argon2-cffi` with Argon2id and no Passlib runtime dependency. The configured baseline is `memory_cost=19456 KiB`, `time_cost=2`, `parallelism=1`, `hash_len=32`, and `salt_len=16`. The first three values match the current OWASP Password Storage Cheat Sheet minimum baseline ([1]) and are consistent with the `argon2-cffi` parameter documentation ([2]).

A bounded semaphore limits concurrent hash and verify operations. Existing `$pbkdf2-sha256$...` hashes are verified through a compatibility path and upgraded to Argon2id after a successful login. Malformed legacy or Argon2id hashes produce the generic `401 INVALID_CREDENTIALS` response rather than an internal error. Login timing for a missing account uses a dummy hash created with the same Argon2id profile.

The 50-operation benchmark used 50 worker threads and a semaphore of 4. It recorded p50 289.48 ms, p95 490.42 ms, p99 513.47 ms, total elapsed 522.09 ms, and RSS delta 19.98 MiB. These are sandbox measurements, not a production capacity claim; staging hardware must be measured before changing defaults.

The concurrency regression test was rewritten so it does not depend on wall-clock timing. It runs on one CPU with `taskset -c 0`, proves `max in-flight <= semaphore`, permits either a correct hash or `PasswordHashBusy`, and completed successfully in `2.60s`.

### Token version and account security

`users.token_version` and `users.is_active` are added by migration `003_auth_versioning`. Access tokens carry the `tv` claim. PostgreSQL is the source of truth for the version on every authenticated request; Redis is not used for token-version comparison. Security changes bump the version, revoke the user's refresh-token family, and emit the security audit event. Covered invalidation events are password change, role change, account disablement, and logout-all.

The routes added or hardened in this unit include:

- `POST /auth/change-password`
- `POST /auth/logout-all`
- `GET /users`
- `PATCH /users/{user_id}`
- `POST /auth/invitations/{invitation_id}/cancel`

They have central policy entries, hand-written golden entries, HTTP role coverage, tenant-scoped BOLA tests, and mass-assignment tests. User management prevents cross-tenant access, self-role changes, self-disablement, and removal or disabling of the last active tenant administrator.

The security suite explicitly proves that `new_password == current_password` is rejected with `422 NEW_PASSWORD_MUST_DIFFER`. The per-user password-change limiter is also covered independently of the per-IP and per-account-IP login limits.

## Discovered after handoff and remediation

The manager review identified four issues that were not sufficiently demonstrated in the first delivery:

1. **DB pool exhaustion during login:** Argon2 work was initially performed while a SQLAlchemy session could retain a pool connection. Login was refactored into a short read session, hashing outside any DB connection, and a short state-change session. Pool sizing is now Settings-driven, and SQLAlchemy pool timeout maps to `503 SERVICE_BUSY` with `Retry-After: 1`.
2. **Global unauthenticated login bucket:** A global login token bucket could deny legitimate users when unrelated anonymous traffic consumed it. The bucket and its settings/tests were removed. Per-IP, per-account-IP, and bounded hash-concurrency controls remain. ADR-005 records the decision to move distributed flood controls to the edge/Cloudflare phase rather than use a globally consumable application budget.
3. **Pre-auth audit cardinality:** Nonexistent-account attempts no longer create one audit row per email. They are counted through Redis/process-local metrics; known-user failures aggregate to one row per user/IP-prefix/minute; a configurable global cap emits a `preauth_events_dropped` summary event.
4. **Wall-clock hashing test:** The old concurrent hashing test was replaced by semaphore/in-flight assertions and a one-CPU execution proof, avoiding timing-based flakiness.

The final remediation also closed a mutation-test gap for invitation cancellation. A real HTTP BOLA test creates an invitation in tenant A, attempts cancellation using tenant B credentials, requires uniform `404 RESOURCE_NOT_FOUND`, then verifies tenant A can cancel it. The test passes against PostgreSQL and the corresponding tenant predicate mutant is now `FAIL_DETECTED`. The `patch_user::2` survivor is explicitly classified as equivalent because `User.id` is globally unique; removing the additional tenant predicate cannot select another tenant's user.

## Verification evidence

The final local checks used real PostgreSQL and Redis configuration. The test bootstrap printed the active dialect:

```text
[test-bootstrap] database dialect: postgresql
```

The complete backend suite after remediation was:

```text
198 passed, 1 skipped in 91.02s
```

The only skipped test is the dedicated database-role proof when no special role-proof URL is supplied locally. The CI job supplies the required owner/application-role setup and passed it successfully.

The focused security and pool checks were also green:

```text
19 passed
```

The targeted invitation BOLA regression and PostgreSQL proof were:

```text
[test-bootstrap] database dialect: postgresql
1 passed, 18 deselected in 1.98s
```

The final mutation run on the latest remediation commit was:

```text
discovered=24 tested=19 classified=5
```

All 24 discovered tenant predicates were exercised. There were 19 `FAIL_DETECTED` mutants and 5 explicitly classified equivalent survivors; there were **zero unclassified survivors** and zero remaining `test-gap` survivors. The five equivalent cases are the tenant-scoped uniqueness constraint for idempotency, globally unique user/refresh identifiers, and the verified JWT subject-plus-tenant identity cases.

Static and migration checks were green:

```text
ruff check backend scripts
All checks passed!
ruff format --check backend scripts
26 files already formatted
mypy backend/app --ignore-missing-imports
Success: no issues found in 4 source files
alembic check
No new upgrade operations detected.
git diff --check
```

The PostgreSQL migration proof completed downgrade/upgrade/check, and the SQLite compatibility path remains guarded for PostgreSQL-specific audit triggers and privileges.

## Audit-log implementation

ADR-003 is **Approved**. Migration `004_audit_log` creates the composite primary key `(id, occurred_at)`, database-generated UTC time, tenant/actor fields, IP prefix/HMAC fields, pseudonymous subject hash, request ID, and allow-listed JSON details. PostgreSQL installs row-level UPDATE/DELETE and statement-level TRUNCATE rejection triggers and revokes those mutations from `PUBLIC`; SQLite skips PostgreSQL-specific controls while preserving the schema for local tests.

Writers cover successful and failed login, password change, role change, account disablement, logout-all, refresh-token reuse, invitation creation, and invitation cancellation. State-change audit rows are added to the same SQLAlchemy transaction; pre-auth events use an independent transaction and bounded aggregation. Audit tests cover secrets, IP prefix/HMAC/key ID, request ID, append-only mutation rejection, pre-auth aggregation/cap behavior, and transaction rollback behavior.

CI proves append-only behavior with a separately owned audit table and a non-owner, non-superuser application role, even when that application role has `GRANT ALL`: UPDATE, DELETE, and TRUNCATE are rejected by the database controls. This role proof is green in the CI run linked above.

## Known constraints and gate

The email address remains globally unique by the current product decision. Process-local benchmarks and counters are not multi-worker production observability. Audit retention/partition cleanup is deferred to phase 5. The global distributed login-flood control is intentionally deferred to the edge/Cloudflare phase under ADR-005.

**Phase gate:** Do not begin 1-d-b or any later phase until the manager explicitly accepts this 1-d-a report. No 1-d-b work has been started.

## References

[1]: https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html "OWASP Password Storage Cheat Sheet"
[2]: https://argon2-cffi.readthedocs.io/en/stable/parameters.html "argon2-cffi Parameters"
