# One image for the API, worker and demo services (uv workspace).
#
# Two stages: uv and its download cache are needed only to build the virtualenv, so the
# runtime image gets just the environment and the application files.
FROM python:3.12-slim AS build

COPY --from=ghcr.io/astral-sh/uv:0.8 /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 UV_LINK_MODE=copy UV_PROJECT_ENVIRONMENT=/opt/venv

WORKDIR /app
COPY pyproject.toml uv.lock ./
COPY apps/api/pyproject.toml apps/api/
COPY packages/cli/pyproject.toml packages/cli/
COPY packages/sdk/pyproject.toml packages/sdk/
COPY packages/guardrails/pyproject.toml packages/guardrails/
COPY packages/gateway/pyproject.toml packages/gateway/
COPY packages/model-proxy/pyproject.toml packages/model-proxy/
COPY examples/customer-service/pyproject.toml examples/customer-service/
COPY examples/sdk-agent/pyproject.toml examples/sdk-agent/
COPY examples/trip-desk/pyproject.toml examples/trip-desk/
COPY apps/api/src apps/api/src
COPY packages/cli/src packages/cli/src
COPY packages/sdk/src packages/sdk/src
COPY packages/guardrails/src packages/guardrails/src
COPY packages/gateway/src packages/gateway/src
COPY packages/model-proxy/src packages/model-proxy/src
COPY examples/customer-service/src examples/customer-service/src
COPY examples/sdk-agent/src examples/sdk-agent/src
COPY examples/trip-desk/src examples/trip-desk/src
# the download cache is a build-time mount: reused across builds, never in an image layer
RUN --mount=type=cache,target=/root/.cache/uv uv sync --frozen --no-dev --all-packages

COPY alembic.ini ./
COPY migrations migrations
COPY scenarios scenarios
COPY policies policies
COPY datasets datasets
COPY infra/deploy-targets.yaml infra/
COPY examples/customer-service/gateway/gateway.yaml examples/customer-service/gateway/tools.lock.json examples/customer-service/gateway/

FROM python:3.12-slim
# Debian security fixes land before the python base image is rebuilt with them
RUN apt-get update && apt-get upgrade -y --no-install-recommends && rm -rf /var/lib/apt/lists/*
ENV PATH="/opt/venv/bin:$PATH" PYTHONPATH=/app PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /app
# workspace packages are installed editable, so the environment points into /app: same paths
COPY --from=build /opt/venv /opt/venv
COPY --from=build /app /app

RUN useradd --system --uid 10001 agentrel && mkdir /state && chown agentrel /state
USER agentrel
EXPOSE 8000
