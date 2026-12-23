# syntax=docker/dockerfile:1.7
# One image, three entry points (api, worker, mcp-server), selected by command.

FROM python:3.12-slim AS base
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    UV_PROJECT_ENVIRONMENT=/opt/venv \
    UV_PYTHON_DOWNLOADS=never \
    UV_LINK_MODE=copy \
    PATH=/opt/venv/bin:$PATH \
    PYTHONPATH=/app:/app/packages:/app/apps/api:/app/apps/worker:/app/apps/mcp-server
COPY --from=ghcr.io/astral-sh/uv:0.10.10 /uv /usr/local/bin/uv
WORKDIR /app
COPY pyproject.toml uv.lock ./

FROM base AS deps
RUN uv sync --frozen --no-dev

# Development and CI image: runtime dependencies plus test and lint tooling.
FROM base AS dev
RUN uv sync --frozen
COPY . .
CMD ["pytest"]

FROM python:3.12-slim AS runtime
ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH \
    PYTHONPATH=/app:/app/packages:/app/apps/api:/app/apps/worker:/app/apps/mcp-server
RUN groupadd --system --gid 10001 app && useradd --system --uid 10001 --gid app --no-create-home app
WORKDIR /app
COPY --from=deps /opt/venv /opt/venv
COPY packages ./packages
COPY agents ./agents
COPY apps ./apps
COPY prompts ./prompts
COPY config ./config
COPY migrations ./migrations
USER 10001:10001
CMD ["python", "-m", "api_service.main"]
