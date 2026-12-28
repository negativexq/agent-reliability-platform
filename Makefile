SHELL := /bin/bash
export PYTHONPATH := .
UV ?= uv
API_KEY ?= $(shell grep -E '^AGENTREL_BOOTSTRAP_ADMIN_KEY=' .env 2>/dev/null | cut -d= -f2)

.PHONY: help setup db migrate seed dev api worker demo-services web test test-unit test-integration test-e2e lint typecheck two-agents demo ci-gate images demo-images release-candidate clean

help: ## list targets
	@grep -E '^[a-z-]+:.*##' $(MAKEFILE_LIST) | awk -F':.*## ' '{printf "  %-18s %s\n", $$1, $$2}'

setup: ## install Python + web dependencies, create .env
	@test -f .env || cp .env.example .env
	python3 scripts/ensure_gateway_key.py
	$(UV) sync --all-packages
	cd apps/web && npm install

db: ## start PostgreSQL (docker compose)
	@test -f .env || cp .env.example .env
	@python3 scripts/ensure_gateway_key.py  # compose requires the demo secrets a newer checkout adds
	docker compose up -d --wait postgres

migrate: db ## apply database migrations
	$(UV) run alembic upgrade head

seed: migrate ## create demo workspace and dev API keys
	$(UV) run python -m agentrel_api.seed

dev: seed ## run API, worker, demo agent/backend and web UI (Ctrl-C stops all)
	./scripts/dev.sh

api: ## run only the API
	$(UV) run uvicorn agentrel_api.main:app --reload --port 8000

worker: ## run only the worker
	$(UV) run --env-file .env python -m agentrel_api.workers.runner

demo-services: ## run the demo agent (8100) and mock backend (8101)
	$(UV) run --env-file .env uvicorn cs_demo.backend:app --port 8101 & $(UV) run --env-file .env uvicorn cs_demo.agent:app --port 8100

GW_DIR = examples/customer-service/gateway
tool-gateway: ## run the demo's tool gateway (8300) for agent 4.3.0; set AGENTREL_GATEWAY_KEY to send receipts
	@test -f $(GW_DIR)/gateway.key || $(UV) run agentrel-gateway keygen --out $(GW_DIR)/gateway.key
	@python3 scripts/ensure_gateway_key.py
	$(UV) run --env-file .env agentrel-gateway serve --config $(GW_DIR)/gateway.yaml --port 8300 \
		$(if $(AGENTREL_GATEWAY_KEY),--platform http://localhost:8000)

two-agents: ## two agents in two programs behind a gateway of their own (needs `make dev`)
	AGENTREL_API_KEY=$(API_KEY) ./examples/two-agents/run.sh $(VERSION)

web: ## run the web UI (Vite)
	cd apps/web && npm run dev

test: db ## unit, integration and e2e tests, in PARTS (default 4) parts at the same time
	UV=$(UV) ./scripts/test.sh

test-unit: ## unit tests (no database)
	$(UV) run pytest tests/unit

test-integration: db ## integration + e2e tests against real PostgreSQL
	$(UV) run pytest tests/integration tests/e2e

test-e2e: db ## end-to-end release story only
	$(UV) run pytest tests/e2e

test-browser: db ## the console in Chromium against the API (uv sync --group browser; playwright install chromium)
	$(UV) run --group browser pytest tests/browser

lint: ## ruff lint + format check
	$(UV) run ruff check apps packages examples tests
	$(UV) run ruff format --check apps packages examples tests

typecheck: ## mypy + tsc
	$(UV) run mypy apps/api/src packages/cli/src packages/sdk/src packages/gateway/src packages/model-proxy/src packages/guardrails/src \
		examples/customer-service/src examples/trip-desk/src examples/sdk-agent/src examples/crewai-agent/src \
		examples/langgraph-agent/src examples/openai-agents-agent/src examples/pydantic-ai-agent/src \
		examples/two-agents/src
	cd apps/web && npx tsc -b

demo: ## register demo + run v1/v2/v3 + release gates (needs `make dev` running)
	AGENTREL_API_KEY=$(API_KEY) ./scripts/demo.sh

images: ## build the platform image (agentrel-py:dev)
	docker build -f infra/python.Dockerfile -t agentrel-py:dev .

demo-images: images ## build the deployable demo agent images (5.0.0, 5.1.0, 5.1.1)
	./scripts/build_demo_images.sh

release-candidate: ## deploy VERSION to test, evaluate it there and gate it (needs `make dev`)
	AGENTREL_API_KEY=$(API_KEY) ./scripts/release_pipeline.sh candidate $(VERSION)

clean: ## stop containers and remove volumes
	docker compose down -v
