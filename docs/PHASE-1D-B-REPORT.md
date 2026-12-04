# Phase 1-d-b Report — Email Recovery and Platform Administration

- **Status:** Implementation complete; awaiting manager acceptance
- **Scope:** EmailSender abstraction, email verification, password recovery, email invitations, platform-admin trust boundary, TOTP, recovery codes, and platform-mediated tenant provisioning
- **Commits:** `e579165` (email/recovery), `d6806f5` (platform admin/TOTP), `105f78b` (tenant predicate manifest/classification remediation)
- **CI:** [GitHub Actions run 47336411853](https://github.com/Mu15-10/smart-supply-chain/actions/runs/47336411853) — successful on `105f78b0a3a2fe2041833456c96e2ad6eabe0b84`

## Delivered

### Email boundary and verification

`EmailSender` is an abstract application boundary with logging, SMTP, and capturing implementations. Registration and action-token delivery use this boundary rather than embedding an SMTP client in route handlers. The SMTP implementation uses the configured sender, host, port, credentials, and STARTTLS settings.

Registration creates a one-time `email_verification` action token stored only as a SHA-256 hash. The token is delivered through `EmailSender`; it is not returned in the registration response. `POST /auth/verify-email` consumes the token under a row lock and sets `users.email_verified_at`. Reuse and expiry return the generic invalid/expired response.

### Password recovery

`POST /auth/password-reset/request` has an anti-enumeration response: syntactically valid requests return `202` and `{"data":{"accepted":true}}` for both existing and missing addresses. A token is issued only for an active user, stored hashed, delivered through `EmailSender`, and consumed once by `POST /auth/password-reset/confirm`. Confirmation hashes the new password with the existing Argon2id path, bumps `token_version`, and invalidates the prior authenticated session state.

### Platform-admin boundary

Platform administrators are stored separately from tenant users. Platform access tokens use an independent secret, issuer, audience, and `scope=platform_admin`; a customer JWT is rejected on platform routes and a platform JWT is rejected on customer routes. TOTP secrets are encrypted at rest with Fernet. TOTP verification accepts the configured 30-second window. Recovery-code values are stored as HMAC-SHA256 hashes and each accepted recovery code is marked used under a row lock.

Tenant creation is initiated only by an authenticated platform administrator through `POST /platform/tenants/invitations`. Acceptance creates the tenant and its initial admin user, marks that email verified, and consumes the invitation. In production, `RETURN_INVITATION_TOKEN` is forced off by settings validation, so the invitation token is delivered only through `EmailSender` and is not included in the HTTP response. The test environment intentionally enables the response token so the acceptance flow can be exercised without an external mailbox.

## Route and security coverage

All new routes have central policy entries and explicit golden-table coverage. The email and platform routes are included in the tenant-predicate manifest and mutation classification. The latest guard/mutation run after the new predicates reported:

```text
manifest guard passed: 26 tenant predicates
...
discovered=26 tested=19 classified=7
```

The 19 mutants were detected by tests. The seven survivors are explicitly classified equivalent because of globally unique user/action identities or the tenant-scoped idempotency uniqueness constraint. There are zero unclassified survivors and zero remaining unclassified test-gap survivors.

## Verification evidence

The targeted PostgreSQL/Redis-backed route and authorization suite completed with the bootstrap dialect proof:

```text
[test-bootstrap] database dialect: postgresql
100 passed in 31.91s
```

The migration check was then run from the correct `backend` working directory against PostgreSQL:

```text
INFO  [alembic.runtime.migration] Context impl PostgresqlImpl.
No new upgrade operations detected.
```

The full suite previously completed on the same real PostgreSQL/Redis setup as `205 passed, 1 skipped`; the skipped test is the dedicated database-role proof when the special role-proof URL is not supplied locally. CI supplies that setup. Ruff, format, and mypy were clean before the manifest commit, and the CI run above completed successfully.

## Known constraints and follow-up gates

1. **Initial platform-admin bootstrap:** production currently has no user-facing bootstrap CLI or documented one-time provisioning command; the test helper inserts the first admin directly. A production bootstrap mechanism must be added or documented before go-live, with one-time use, no plaintext TOTP/recovery-code persistence, and an operational rotation/revocation procedure.
2. **TOTP/recovery lifecycle management:** login and one-time recovery-code consumption are implemented, but authenticated enrollment, rotation, revocation, and replacement-code issuance endpoints are not yet implemented. This remains a follow-up security unit, not an acceptance claim in this report.
3. **Audit events:** the shared append-only audit system is implemented in 1-d-a, but dedicated audit event coverage for email verification, password-reset request/confirmation, platform-admin login, recovery-code use, and tenant provisioning should be added before go-live if those events are required by the operating policy.
4. **Email delivery operations:** SMTP connectivity, DNS reputation, bounce handling, and provider credentials were not exercised against a real external SMTP provider in this sandbox. The SMTP implementation and configuration validation are covered; provider acceptance remains an operational staging check.
5. **Global email uniqueness:** email remains globally unique by product decision and is documented as a known constraint.
6. **Process-local diagnostics:** capturing/logging senders and local counters are test/development facilities; they are not multi-worker delivery or observability guarantees.

**Gate:** This report does not authorize a later phase. Manager acceptance is required after reviewing the evidence and the four listed go-live follow-ups, especially bootstrap and TOTP/recovery lifecycle management.
