# API image. Optional extras via a build arg: the default stays light (lexical-only search);
# the monitor service builds with the embedding model so it can stage proposals.
FROM python:3.12-slim-bookworm AS base

COPY --from=ghcr.io/astral-sh/uv:0.9.26 /uv /uvx /bin/

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/app/.venv

WORKDIR /app

ARG VIETLAW_EXTRAS="agent otel"

# Dependencies first for layer caching.
COPY pyproject.toml uv.lock README.md ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev $(printf -- '--extra %s ' $VIETLAW_EXTRAS) --no-install-project

COPY src ./src
COPY migrations ./migrations
COPY alembic.ini ./
# Eval datasets: the update pipeline's retrieval_regression gate reads them, and /eval lists them.
COPY eval ./eval
# Seed and sample manifests (`vietlaw seed`, `vietlaw sample load`); the raw store itself is a volume.
COPY data ./data
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev $(printf -- '--extra %s ' $VIETLAW_EXTRAS)

RUN useradd --create-home --uid 10001 vietlaw && mkdir -p /app/data/raw && chown -R vietlaw /app
USER vietlaw

ENV PATH="/app/.venv/bin:$PATH" \
    VIETLAW_API_HOST=0.0.0.0 \
    VIETLAW_API_PORT=8000

EXPOSE 8000
# Liveness only: a dependency outage must not get the container restarted. Readiness is GET /health/ready,
# which the deploy smoke test uses.
HEALTHCHECK --interval=15s --timeout=3s --start-period=10s --retries=3 \
    CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/health', timeout=2).status == 200 else 1)"

CMD ["vietlaw-api"]
