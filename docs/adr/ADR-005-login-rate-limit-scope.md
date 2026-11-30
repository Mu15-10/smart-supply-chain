# ADR-005: Scope of login rate limiting

- **Status:** Accepted for implementation
- **Date:** 2026-11-30
- **Scope:** Login admission controls in the application and distributed-flood controls at the deployment edge

## Decision

The application must not spend a single global login-attempt budget that can be consumed by unauthenticated clients and thereby deny valid users in unrelated tenants. Global token buckets are removed from the login path.

The application keeps:

- per-source-IP limits;
- per-account-and-source-IP limits;
- bounded password hashing with a timeout and `503 AUTH_BUSY` when the hashing gate is saturated;
- short database transactions that never hold a pool connection during Argon2 work.

Distributed abuse controls that require a shared global budget are an edge responsibility. The production deployment must configure Cloudflare or the selected reverse proxy/WAF in phase 9, using the trusted-proxy contract from ADR-001. The edge policy must be tenant-safe and must not use a single unauthenticated application-wide budget as a substitute for identity-aware controls.

## Rationale

A global application bucket made a healthy login return `429 TOO_MANY_ATTEMPTS` after unrelated failed attempts from many IP addresses. That is a denial-of-service switch controlled by anonymous traffic, so the design is rejected even though it reduced hashing load.

## Acceptance tests

A test sends failed login attempts from 220 distinct source IPs and then logs in successfully from a clean IP. The valid login must succeed with HTTP 200. The test documents the external behavior it models and must fail against the pre-ADR implementation, where the global bucket rejects the clean login.

## Consequences

The application no longer promises a global pre-hash request budget. Capacity protection is provided by the hashing semaphore and database-pool timeout, while distributed rate limiting is a deployment concern. Phase 9 must document the selected edge provider's actual peer and client-IP headers, configure origin lockdown, and provide an external verification of the policy.
