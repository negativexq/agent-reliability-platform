# Deployable image of the customer service demo agent (Phase 5, ADR-0016).
#
# The behaviour (variant) is baked into the image, so the image id identifies exactly what
# was evaluated and what gets deployed. Labels let the deployment adapter check that an image
# belongs to the agent and version it is deployed as.
#
#   docker build -f infra/demo-agent.Dockerfile --build-arg AGENT_VERSION=5.0.0 \
#     --build-arg AGENT_VARIANT=v1 -t agentrel/cs-demo-agent:5.0.0 .
#
# BASE_IMAGE defaults to the platform image (infra/python.Dockerfile, built by
# `docker compose build` or `make images`), which already holds every runtime dependency, so
# building a demo version needs no network access.
ARG BASE_IMAGE=agentrel-py:dev
FROM ${BASE_IMAGE}

USER root
COPY packages/guardrails/src /opt/agent/guardrails
COPY examples/customer-service/src /opt/agent/cs
ARG AGENT_VERSION
ARG AGENT_VARIANT
ARG SOURCE_COMMIT=unknown
RUN test -n "$AGENT_VERSION" && test -n "$AGENT_VARIANT"
ENV PYTHONPATH=/opt/agent/cs:/opt/agent/guardrails \
    PYTHONDONTWRITEBYTECODE=1 \
    CS_AGENT_VARIANT=${AGENT_VARIANT} \
    CS_AGENT_VERSION=${AGENT_VERSION}
LABEL org.agentrel.agent="customer-service" \
      org.agentrel.version="${AGENT_VERSION}" \
      org.agentrel.variant="${AGENT_VARIANT}" \
      org.opencontainers.image.revision="${SOURCE_COMMIT}" \
      org.opencontainers.image.title="cs-demo-agent"
USER 10001
WORKDIR /opt/agent
EXPOSE 8100
CMD ["python", "-m", "uvicorn", "cs_demo.agent:app", "--host", "0.0.0.0", "--port", "8100"]
