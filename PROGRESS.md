# Project progress

## Current gate

- Phase: `1-e` — RLS decision, MongoDB removal, and supply-chain integrity
- Branch: `hardening/phase-0`
- Status: `1-d-c accepted; 1-e implementation complete locally, pending written manager acceptance; G1 not started`
- Last verified commit: `3226035`

## Decisions

- Multi-tenant SaaS for distribution and trading companies in Saudi Arabia first.
- Arabic/RTL first; country packs will make currency, tax, locale and timezone configurable.
- Production public registration is disabled; development may enable it.
- MongoDB was removed from runtime in 1-e; PostgreSQL outbox is the durable event source.
- Modular monolith with one API and a separate worker is the target architecture.
- MIT license is used as the default for this public repository.

## Phase 0 and 1-b tasks

- [done] Documentation and repository hygiene
- [done] Explicit Alembic DDL and round-trip migration test on PostgreSQL
- [done] Central settings and startup validation (initial foundation)
- [blocked] Modular monolith extraction requires a larger behavior-preserving refactor and remains open in phase 0
- [done] PostgreSQL/Redis integration test path with real local services and CI services
- [doing] Request IDs and health readiness; structured JSON logging remains open
- [done] Foundation CI published and green on `f6ab425`
- [done] Local build baseline; load baseline remains open
- [done] 1-b trusted proxy CIDR/XFF remediation, refresh-family logout/reuse hardening, and staging acceptance criteria
- [done-local] 1-c central policy enforcement, generated route/role matrix, HTTP mass-assignment matrix, mixed-ownership BOLA, and mutation proof
- [done-local] 1-c Redis/idempotency audit and RLS prototype with ADR-002 recommendation
- [done-verified] 1-d-c platform-admin lifecycle, bootstrap, TOTP, SMTP, and break-glass CI green on run `47702061736`
- [doing] 1-e RLS staged decision, MongoDB removal, SBOM, image digests, and threat model

## Open decisions

- Production provider and budget remain deployment decisions after measured staging results.
- Global PostgreSQL RLS remains deferred by ADR-002; token versions, MFA, and platform-admin lifecycle are implemented.
- Retention and PDPL assumptions require legal review before go-live.
