# syntax=docker/dockerfile:1.7

# ==============================================================================
# Stage 1: Builder — resolve & compile Python dependencies with uv
# ==============================================================================
FROM python:3.14-slim-bookworm AS builder

RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

COPY --from=ghcr.io/astral-sh/uv:latest /uv /uvx /bin/

ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy

WORKDIR /app

# Install third-party dependencies first for better layer caching
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-install-project

# Copy project source and install gosmart-graphite-agent non-editably
COPY README.md LICENSE ./
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --locked --no-dev --no-editable


# ==============================================================================
# Stage 2: Runtime — minimal, non-root production image
# ==============================================================================
FROM python:3.14-slim-bookworm AS runtime

ARG APP_VERSION=0.1.0
ARG VCS_REF=unknown

LABEL org.opencontainers.image.title="GoSmart.Health Graphite Agent" \
      org.opencontainers.image.description="Unified FastAPI MCP chat workspace backed by Genkit and GoSmart Account Neo4j authentication" \
      org.opencontainers.image.url="https://github.com/gosmart-health/gosmart-graphite-agent" \
      org.opencontainers.image.source="https://github.com/gosmart-health/gosmart-graphite-agent" \
      org.opencontainers.image.version="${APP_VERSION}" \
      org.opencontainers.image.revision="${VCS_REF}" \
      org.opencontainers.image.licenses="Apache-2.0"

RUN groupadd --gid 1000 gosmart \
    && useradd --uid 1000 --gid 1000 --create-home --shell /bin/bash gosmart

WORKDIR /app

# Copy compiled virtual environment
COPY --from=builder --chown=gosmart:gosmart /app/.venv /app/.venv

RUN mkdir -p /app/logs /home/gosmart/.gosmart-health/mcp \
    && chown -R gosmart:gosmart /app/logs /home/gosmart/.gosmart-health

ENV PATH="/app/.venv/bin:$PATH" \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    GOSMART_AGENT_HOST=0.0.0.0 \
    GOSMART_AGENT_PORT=8087 \
    GOSMART_AGENT_RELOAD=false \
    GOSMART_AGENT_LOG_DIR=/app/logs

USER gosmart

EXPOSE 8087

HEALTHCHECK --interval=30s --timeout=5s --start-period=20s --retries=3 \
    CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen(f'http://127.0.0.1:{os.environ.get(\"GOSMART_AGENT_PORT\", \"8087\")}/api/v1/health', timeout=4)"]

ENTRYPOINT ["uvicorn", "gosmart_graphite_agent.main:app"]
CMD ["--host", "0.0.0.0", "--port", "8087"]
