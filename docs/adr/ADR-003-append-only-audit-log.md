# ADR-003: Append-only audit log

- **Status:** Proposed — implementation blocked pending manager approval
- **Date:** 2026-11-28
- **Scope:** 1-d-a audit-log design only; no production table or migration is included in this change.

## Context

The application needs a security audit trail for successful and failed login, password changes, role changes, account disabling, logout-all, refresh-token reuse, and invitation creation/cancellation. The record must remain useful for incident response without storing raw credentials or unnecessary personal data.

## Decision pending approval

The proposed record stores `user_id` only for the actor and target references. It stores no email or display name. If a user is deleted for PDPL/privacy handling, the user row is hidden or anonymized in `users`; the audit record is not edited or deleted.

Each event is designed to contain:

- actor `user_id` and target `user_id` where applicable;
- `tenant_id`;
- action/event type;
- target type and target identifier where needed;
- a normalized client IP (`/24` for IPv4 and `/48` for IPv6), or a keyed one-way hash when retention policy requires it;
- `request_id`;
- event time in UTC;
- a strictly allow-listed, redacted details object.

The details contract must reject or redact passwords, access tokens, refresh tokens, invitation tokens, raw email addresses, and equivalent secrets. The log must not contain credentials or raw email addresses.

## Integrity options and recommendation

Two integrity designs were evaluated:

1. **Database append-only controls:** the application role receives `INSERT` and `SELECT` only; `UPDATE`, `DELETE`, and `TRUNCATE` are revoked, and a database trigger rejects attempted mutation. This has low write overhead and is straightforward to operate.
2. **Hash chain:** every row stores a digest over the prior row digest and the canonical current event. This makes tampering detectable across a stream but introduces ordering, partitioning, repair, and concurrent-writer complexity. A monthly partition would require an explicit chain-boundary protocol.

**Recommendation:** use database append-only controls as the first production control. Defer hash-chain adoption until a threat-model review proves that database-role compromise is in scope and the operational cost is justified. A future chain can be added as a separate versioned design without changing the event contract.

## Partitioning

The table should be designed with a UTC event-time key that permits monthly partitioning. Monthly partition creation, retention, and archival are explicitly deferred to phase 5; this ADR does not authorize implementing partitions now.

## Required implementation proof after approval

The implementation must create the table and a migration, revoke `UPDATE`, `DELETE`, and `TRUNCATE` from a dedicated non-owner, non-superuser application role, and add a trigger that rejects mutation. Tests must connect using that application role and prove that both `UPDATE` and `DELETE` fail. Tests must also prove the required event coverage and the absence of passwords, tokens, and raw emails.

## References

- [1] OWASP Logging Cheat Sheet — audit event and data minimization guidance.
- [2] European Union, Regulation (EU) 2016/679 (GDPR), principles relevant to data minimization and storage limitation.
