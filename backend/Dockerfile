FROM python:3.12-slim@sha256:5b5fe805d367f8f5a359ded6ab2652b7f9a206453ee6ee789c0045ba6ec15016
WORKDIR /app
RUN apt-get update \
    && apt-get upgrade -y \
    && rm -rf /var/lib/apt/lists/*
COPY pyproject.toml .
COPY uv.lock .
RUN python -m pip install --no-cache-dir uv==0.13.7 \
    && uv sync --locked --no-dev --no-install-project
COPY app ./app
COPY db ./db
COPY alembic.ini .
COPY alembic ./alembic
RUN uv sync --locked --no-dev
RUN useradd --create-home --uid 10001 appuser && chown -R appuser:appuser /app
USER appuser
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 CMD python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8000/health/live')"
