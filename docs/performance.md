# Performance baseline — phase 0

This is a build and local smoke baseline, not a production capacity claim. A PostgreSQL/Redis load run and the approved 50,000-product/5,000,000-movement dataset require Docker or a staging environment and remain open.

## Evidence captured 2026-11-20

- Frontend command: `npm ci --prefix dashboard && npm run build --prefix dashboard`
- Vite build completed successfully.
- Generated assets: JavaScript `262,706` bytes and CSS `26,900` bytes before gzip. The build output reported JavaScript gzip size `80.83 kB` and CSS gzip size `6.21 kB`.
- Backend smoke suite: `pytest -q backend` completed with 4 tests passing and one migration test skipped without `TEST_DATABASE_URL` at the time of the baseline.

## Not measured yet

- p95 read/write latency at 50 concurrent users.
- PostgreSQL query plans and N+1 query count on production-shaped data.
- 100,000-product stress test and 5,000,000 movement dataset.
- LCP on emulated 4G and Lighthouse budgets.

## 1-d-a password hashing

Argon2id starts with the OWASP minimum profile documented in [OWASP Password Storage Cheat Sheet](https://cheatsheetseries.owasp.org/cheatsheets/Password_Storage_Cheat_Sheet.html): `memory_cost=19456 KiB`, `time_cost=2`, and `parallelism=1`. The application uses `argon2-cffi` and limits concurrent hash operations with a bounded semaphore.

The capacity rule is:

`password-hash-memory-budget >= argon2_memory_cost_kib × password_hash_concurrency`

This is a lower-bound planning calculation. Native allocator overhead, Python process memory, database connections, and other workers must be added before production capacity is approved. The default semaphore is 4, so the Argon2 working-set lower bound is 76 MiB per process. This is a starting point, not a production sizing claim.

The acceptance measurement is 50 concurrent login/hash operations on the target environment. Record p50, p95, p99, total duration, and process RSS before/after. A production value is not accepted from the sandbox benchmark alone; staging hardware must be measured before changing the defaults.

### Measurement record

- Environment: Manus sandbox, Linux process benchmark; not production capacity evidence.
- Command: `python scripts/benchmark_password_hash.py --samples 50 --workers 50 --concurrency 4`
- Profile: Argon2id, `memory_cost=19456 KiB`, `time_cost=2`, `parallelism=1`.
- Sample: 50 concurrent operations.
- p50: 289.48 ms; p95: 490.42 ms; p99: 513.47 ms.
- Total elapsed: 522.09 ms.
- RSS before/after: 16.74 MiB / 36.72 MiB; delta 19.98 MiB.
- Capacity decision: do not change defaults from this sandbox run; repeat on production-shaped staging hardware before approval.

### Endpoint-level login-flood smoke

The reusable command is `python scripts/benchmark_password_hash.py --mode endpoint --samples 80`. It sends 80 concurrent failed login requests and polls `/health/live` and authenticated `/inventory` 40 times in the same in-process TestClient run. After the bounded hash executor, one-second acquisition timeout, async health handlers, and global Redis token bucket were added, the run recorded:

- Endpoint p50: 223.94 ms.
- Endpoint p95: 703.27 ms.
- Endpoint requests measured: 40.
- Unexpected statuses: none.

The manager-provided pre-fix observation was approximately 1,237 ms p50 for `/health/live` and approximately 2,000 ms for authenticated inventory under 80 concurrent failed logins. Those values are review evidence, not a reproduced production benchmark. The new run is also an in-process smoke measurement, not a production capacity claim; repeat it against staging hardware and a deployed service before setting an SLO.
