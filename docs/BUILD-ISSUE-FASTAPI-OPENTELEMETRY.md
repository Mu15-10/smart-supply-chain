# Build issue: FastAPI telemetry compatibility

## Observation

A clean editable install that resolved the unconstrained dependency range selected a FastAPI release in the `0.165.x` line together with `opentelemetry-api` in the `1.46.x` line. In the manager's clean virtualenv, every request failed inside FastAPI telemetry with:

```text
TypeError: get_logger() takes 1 positional argument but 3 positional arguments were given
```

The same application was observed to work with `opentelemetry-api` versions `1.36`, `1.38`, and `1.40`.

## Mitigation in this repository

- `backend/pyproject.toml` now requires Python `>=3.12,<3.13` and temporarily caps FastAPI at `<0.162`.
- `backend/uv.lock` records exact artifacts and SHA-256 hashes.
- CI and the backend Dockerfile install through `uv sync --locked`; they no longer resolve the application dependencies with an unconstrained `pip install`.
- CI includes a clean-install smoke test that calls `/health/live` and `/openapi.json` after the locked environment is installed.

The current lock resolves FastAPI `0.161.1`, Starlette `1.10.0`, and `opentelemetry-api 1.46.1`; the locked combination passed the local smoke test. The cap is intentionally conservative and temporary: remove it only after an upstream compatibility fix is confirmed by a fresh virtualenv smoke test and CI.

## Follow-up

Open an upstream/project issue to track the FastAPI telemetry incompatibility and record the first release pair proven safe to uncap. Do not widen the FastAPI range based only on package metadata; repeat the clean-install request smoke test first.
