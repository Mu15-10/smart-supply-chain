# Platform Admin Runbook — 1-d-c

## Bootstrap once

Run from `backend/` after the database has been migrated:

```bash
uv run --locked python -m app.cli platform-admin bootstrap
```

The CLI asks for the email and reads the password twice with `getpass`; the password is not accepted from argv or environment variables. It refuses to run when any platform admin already exists. After the transaction commits, stdout prints the email, one TOTP seed/`otpauth://` URI, and recovery codes exactly once. Store them in the approved secret vault immediately; they are never written in plaintext to the database, logs, or an HTTP response.

The database stores only an encrypted Fernet TOTP ciphertext and HMAC-SHA256 recovery-code hashes. A crash after commit but before copying stdout makes the one-time material unavailable by design; use the approved break-glass procedure to reset TOTP rather than reading database data.

## Break-glass procedure

Break-glass is deliberately CLI-only; there is no HTTP endpoint. Before running it, the incident commander must create a short-lived approval file containing the exact marker below and retain it with the incident record:

```text
MADAR-BREAK-GLASS-APPROVED: incident=<ticket>; approver=<two-person-approval>; expires=<UTC timestamp>
```

Then run one of:

```bash
uv run --locked python -m app.cli platform-admin break-glass unlock-limiter --approval-file /secure/incident-approval.txt
uv run --locked python -m app.cli platform-admin break-glass reset-totp --approval-file /secure/incident-approval.txt
```

The operator is prompted for the admin email. `unlock-limiter` removes only the distributed second-factor limiter key. `reset-totp` replaces the encrypted TOTP seed and all recovery-code hashes and prints replacement material once. Both actions bump platform `token_version`, write the independent `platform_break_glass` audit event, and must be followed by deletion of the approval file and vaulting of the output.

Operational trade-off: anyone who possesses the platform password and can satisfy the external approval process can recover a lost second factor for a limited incident window. The approval file, two-person review, expiry, audit event, and post-incident rotation are the compensating controls.

## Lifecycle and safety invariants

- TOTP rotate and recovery-code replacement require the current password plus the current TOTP/recovery factor. Old recovery codes are marked used before replacement codes are inserted.
- Revoke clears the encrypted ciphertext and marks every recovery code used; login fails closed until break-glass reset or a separately approved enrollment flow.
- Platform logout and password/TOTP changes bump `token_version`, invalidating existing platform access tokens.
- Admin status changes lock the complete small admin set in PostgreSQL before counting active admins. Concurrent requests cannot disable the last active admin.
- Limiter activation emits a warning and an aggregated audit event; counters remain distributed in Redis while diagnostic process-local counters are not treated as Prometheus-grade metrics.

## Four-question review for each new component

| Question | Answer for 1-d-c |
|---|---|
| What if the operation fails? | DB transactions roll back; SMTP certificate validation fails closed; Redis limiter failure remains fail-closed in production; CLI exits without printing material before commit. |
| What if two operate concurrently? | TOTP/recovery rows use row locks; admin status locks all admins before the last-admin count; PostgreSQL unique constraints protect bootstrap and recovery hashes. |
| What if the process crashes? | No plaintext secret is recoverable from the DB; committed bootstrap material is intentionally one-time; break-glass reset is the recovery path. SMTP is retried by the existing outbox worker. |
| What is stored at rest? | Fernet-encrypted TOTP ciphertext, HMAC recovery hashes, password Argon2id hashes, and append-only audit metadata without secrets. |

The regression suite injects SMTP certificate trust failure, exercises worker/CLI transaction boundaries, checks no secret appears in logs or DB text, and runs the admin-disable race against real PostgreSQL.
