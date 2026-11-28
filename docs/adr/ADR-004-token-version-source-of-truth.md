# ADR-004: PostgreSQL is the source of truth for token version

- **Status:** Accepted for 1-d-a remediation
- **Date:** 2026-11-29
- **Scope:** Access-token invalidation and account activation checks

## Decision

Every authenticated request reads `users.token_version` and `users.is_active` from PostgreSQL and compares them with the JWT `tv` claim. Redis is not used for the token-version comparison and no `auth-token-version:<user_id>` key is written or read.

A token-version bump and refresh-family revocation remain in the same database transaction as the security state change. Therefore, a password change, role change, account disablement, or logout-all is authoritative immediately after commit and does not depend on cache propagation.

Redis remains an optional accelerator for rate limiters and the JWT deny-list. Redis failure must not produce a `503` from the token-version authentication path; a failed deny-list read is logged and the database decision continues. Rate-limit behavior is governed separately by the limiter policy.

## Rationale and deferred design

The application already queries the `User` row during authentication. A second source of truth could serve a stale version and make revocation timing depend on TTL or invalidation ordering. The simpler DB-only design is therefore selected until measurements demonstrate a material authentication-read bottleneck.

Any future cache proposal requires a separate ADR after measurement. It must specify a short TTL, an explicit invalidation protocol, failure behavior that never weakens revocation, observability for stale reads, and a proof that cache failure cannot turn an old token valid.

## Verification

The PostgreSQL test `test_auth_uses_db_token_version_when_redis_is_completely_unavailable` models a complete Redis outage. It changes the password, removes Redis, verifies that the old access token is rejected immediately, and fails if the removed auth-token-version key helper is accessed. Login after password change is also covered in the same test before the simulated outage.
