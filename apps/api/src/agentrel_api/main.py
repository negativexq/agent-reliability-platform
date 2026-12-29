import logging
import uuid
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from agentrel_guardrails.vault import SignerUnavailable
from fastapi import Depends, FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy import text

from agentrel_api.core.body_limit import BodyLimit
from agentrel_api.core.body_text import storable_request
from agentrel_api.core.config import check_production, get_settings
from agentrel_api.core.db import get_engine
from agentrel_api.core.errors import AppError, error_response, said
from agentrel_api.core.fair_use import FairUse
from agentrel_api.core.logging import configure_logging, correlation_id
from agentrel_api.core.text import quoted
from agentrel_api.modules import overview
from agentrel_api.modules.agents.router import router as agents_router
from agentrel_api.modules.alerts.router import router as alerts_router
from agentrel_api.modules.annotations.router import router as annotations_router
from agentrel_api.modules.approvals.router import router as approvals_router
from agentrel_api.modules.audit.router import router as audit_router
from agentrel_api.modules.datasets.router import router as datasets_router
from agentrel_api.modules.deployments.router import router as deployments_router
from agentrel_api.modules.evaluations.router import router as evaluations_router
from agentrel_api.modules.experiments.router import router as experiments_router
from agentrel_api.modules.gateways.router import router as gateways_router
from agentrel_api.modules.gateways.stops import router as stops_router
from agentrel_api.modules.identity.access import router as access_router
from agentrel_api.modules.identity.router import router as identity_router
from agentrel_api.modules.judges.router import router as judges_router
from agentrel_api.modules.llm.router import router as llm_router
from agentrel_api.modules.mcp import server as mcp_server
from agentrel_api.modules.model_proxy.router import router as model_proxy_router
from agentrel_api.modules.monitoring.router import router as monitoring_router
from agentrel_api.modules.mutations.router import router as mutations_router
from agentrel_api.modules.policies.router import router as policies_router
from agentrel_api.modules.releases.router import router as releases_router
from agentrel_api.modules.scenarios.router import router as scenarios_router
from agentrel_api.modules.security.router import router as security_router
from agentrel_api.modules.tracing.router import router as tracing_router

log = logging.getLogger("agentrel.api")


def _validation_message(errors: list[Any]) -> str:
    """The first problem in words ("assertions: check 1 (...): ..."), so clients that show only
    the message still say what to fix; every error stays in `details`."""
    if not errors:
        return "request validation failed"
    e = errors[0]
    where = ".".join(str(p) for p in e.get("loc", ())[1:])
    msg = said(e)
    more = f" (and {len(errors) - 1} more)" if len(errors) > 1 else ""
    return f"{where}: {msg}{more}" if where else f"{msg}{more}"


@asynccontextmanager
async def lifespan(_: FastAPI) -> AsyncIterator[None]:
    async with mcp_server.running():
        yield


def create_app() -> FastAPI:
    settings = get_settings()
    check_production(settings)
    configure_logging(settings.log_level)
    app = FastAPI(
        lifespan=lifespan,
        title="AgentReliability API",
        version="0.1.0",
        description="Agent Reliability Engineering Platform",
        openapi_url="/api/v1/openapi.json",
        docs_url="/api/docs",
        dependencies=[Depends(storable_request)],
    )
    # added before CORS, so inside it: the console can read the refusal
    app.add_middleware(BodyLimit)
    app.add_middleware(FairUse)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origin_list,
        # the console's session cookie (ADR-0026); only for the listed origins, never "*"
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=["X-Correlation-Id", "Retry-After"],
    )

    @app.middleware("http")
    async def correlation(request: Request, call_next):  # type: ignore[no-untyped-def]
        cid = request.headers.get("X-Correlation-Id") or uuid.uuid4().hex
        token = correlation_id.set(cid[:64])
        try:
            response = await call_next(request)
        finally:
            correlation_id.reset(token)
        response.headers["X-Correlation-Id"] = cid[:64]
        return response

    @app.exception_handler(AppError)
    async def apperror_response(_: Request, exc: AppError) -> JSONResponse:
        return error_response(exc.status_code, exc.code, exc.message, exc.details)

    @app.exception_handler(SignerUnavailable)
    async def no_signature(_: Request, exc: SignerUnavailable) -> JSONResponse:
        log.error("nothing was signed: %s", exc)
        return error_response(503, "signer_unavailable", "the signing key cannot be reached; try again")

    @app.exception_handler(RequestValidationError)
    async def validationerror_response(_: Request, exc: RequestValidationError) -> JSONResponse:
        errors = list(exc.errors())
        if errors and all(e.get("loc", ("",))[0] == "path" for e in errors):
            # a malformed id names no resource: same answer as an unknown one
            return error_response(404, "not_found", "not found")
        return error_response(422, "validation_failed", _validation_message(errors), jsonable(errors))

    @app.exception_handler(Exception)
    async def unhandled(_: Request, exc: Exception) -> JSONResponse:
        log.exception("unhandled error")
        return error_response(500, "internal_error", "internal server error")  # no internals leaked

    @app.get("/health", tags=["health"])
    def health() -> dict[str, str]:
        with get_engine().connect() as c:
            c.execute(text("SELECT 1"))
        return {"status": "ok"}

    for r in (
        agents_router,
        datasets_router,
        scenarios_router,
        evaluations_router,
        tracing_router,
        policies_router,
        releases_router,
        audit_router,
        overview.router,
        llm_router,
        judges_router,
        annotations_router,
        experiments_router,
        identity_router,
        access_router,
        mutations_router,
        security_router,
        approvals_router,
        deployments_router,
        gateways_router,
        stops_router,
        model_proxy_router,
        monitoring_router,
        alerts_router,
    ):
        app.include_router(r, prefix="/api/v1")
    mcp_server.mount(app)
    return app


def jsonable(errors: object) -> object:
    from fastapi.encoders import jsonable_encoder

    return jsonable_encoder(quoted(errors), custom_encoder={Exception: str})


app = create_app()
