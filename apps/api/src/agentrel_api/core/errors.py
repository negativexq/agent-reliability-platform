"""Structured error responses: {"error": {"code", "message", "details", "correlation_id"}}."""

from typing import Any

from fastapi.responses import JSONResponse

from agentrel_api.core.logging import correlation_id
from agentrel_api.core.text import printable


def error_response(status: int, code: str, message: str, details: object = None) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={
            "error": {
                "code": code,
                "message": printable(message),
                "details": printable(details),
                "correlation_id": correlation_id.get(),
            }
        },
    )


class AppError(Exception):
    status_code = 400
    code = "bad_request"

    def __init__(self, message: str, details: Any = None):
        super().__init__(message)
        self.message = message
        self.details = details


class NotFound(AppError):
    status_code = 404
    code = "not_found"


class Conflict(AppError):
    status_code = 409
    code = "conflict"


class Forbidden(AppError):
    status_code = 403
    code = "forbidden"


class Unauthorized(AppError):
    status_code = 401
    code = "unauthorized"


class ValidationFailed(AppError):
    status_code = 422
    code = "validation_failed"


def brief_errors(exc: Any, limit: int = 500) -> str:
    """'tools.quote.authentication: Input should be 'required' or 'none'; …' from a pydantic
    ValidationError, instead of its multi-line dump with a docs link per error."""
    parts = [
        f"{'.'.join(str(x) for x in e['loc']) or 'value'}: {e['msg'].removeprefix('Value error, ')}"
        for e in exc.errors(include_url=False)
    ]
    return "; ".join(parts)[:limit]


class PayloadTooLarge(AppError):
    status_code = 413
    code = "payload_too_large"
