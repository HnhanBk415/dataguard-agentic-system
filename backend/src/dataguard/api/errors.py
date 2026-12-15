"""Stable API error envelope and FastAPI exception handlers (no secret leakage)."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException, Request, status
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import Field

from dataguard.core.base import ServiceNotReadyError, StrictModel


class ApiErrorResponse(StrictModel):
    """Canonical error response body across all /api/v1 endpoints."""

    code: str = Field(min_length=1)
    message: str = Field(min_length=1)
    request_id: str = Field(min_length=1)
    details: dict[str, Any] | None = None


STANDARD_ERROR_RESPONSES: dict[int | str, dict[str, Any]] = {
    401: {"model": ApiErrorResponse, "description": "Missing or invalid authentication session"},
    403: {"model": ApiErrorResponse, "description": "Principal lacks required role or permission"},
    404: {"model": ApiErrorResponse, "description": "Resource not found or outside scope"},
    409: {"model": ApiErrorResponse, "description": "Stale package, version drift, or conflict"},
    422: {"model": ApiErrorResponse, "description": "Invalid request payload"},
    501: {"model": ApiErrorResponse, "description": "Endpoint scheduled in a later Sprint task"},
}


def get_request_id(request: Request) -> str:
    return getattr(request.state, "request_id", "unknown")


def register_exception_handlers(app: FastAPI) -> None:
    """Attach canonical JSON error handlers to the FastAPI application."""

    @app.exception_handler(ServiceNotReadyError)
    async def _not_ready_handler(request: Request, exc: ServiceNotReadyError) -> JSONResponse:
        body = ApiErrorResponse(
            code=exc.code,
            message=str(exc),
            request_id=get_request_id(request),
            details={"owner": exc.owner, "planned_sprint": exc.planned_sprint},
        )
        return JSONResponse(
            status_code=status.HTTP_501_NOT_IMPLEMENTED,
            content=body.model_dump(mode="json"),
        )

    @app.exception_handler(RequestValidationError)
    async def _validation_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
        sanitized_errors = [
            {
                "loc": [str(part) for part in err.get("loc", [])],
                "msg": str(err.get("msg", "validation error")),
                "type": str(err.get("type", "value_error")),
            }
            for err in exc.errors()
        ]
        body = ApiErrorResponse(
            code="VALIDATION_ERROR",
            message="Request payload failed strict schema validation.",
            request_id=get_request_id(request),
            details={"errors": sanitized_errors},
        )
        return JSONResponse(
            status_code=422,
            content=body.model_dump(mode="json"),
        )

    @app.exception_handler(HTTPException)
    async def _http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
        code_map = {
            401: "UNAUTHORIZED",
            403: "FORBIDDEN",
            404: "NOT_FOUND",
            409: "CONFLICT",
            422: "VALIDATION_ERROR",
            501: "NOT_IMPLEMENTED",
        }
        code = code_map.get(exc.status_code, f"HTTP_{exc.status_code}")
        message = exc.detail if isinstance(exc.detail, str) else "Request failed."
        body = ApiErrorResponse(
            code=code,
            message=message,
            request_id=get_request_id(request),
        )
        return JSONResponse(status_code=exc.status_code, content=body.model_dump(mode="json"))

    @app.exception_handler(Exception)
    async def _unhandled_handler(request: Request, _exc: Exception) -> JSONResponse:
        body = ApiErrorResponse(
            code="INTERNAL_ERROR",
            message="Unexpected internal server error.",
            request_id=get_request_id(request),
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=body.model_dump(mode="json"),
        )
