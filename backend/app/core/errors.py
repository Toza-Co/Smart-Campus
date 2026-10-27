"""Global exception hierarchy and FastAPI exception handlers."""

from __future__ import annotations

import logging
from typing import Dict, List, Mapping, Optional

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from app.schemas.errors import ErrorBody, ErrorResponse, ValidationErrorItem

logger = logging.getLogger(__name__)

_HTTP_STATUS_CODE_MAP: Dict[int, str] = {
    401: "unauthorized",
    403: "forbidden",
    404: "not_found",
    405: "method_not_allowed",
}

_DEFAULT_HTTP_MESSAGES: Dict[int, str] = {
    401: "Authentication required.",
    403: "You do not have permission to perform this action.",
    404: "The requested resource was not found.",
    405: "Method not allowed for this endpoint.",
}


class AppError(Exception):
    """Base exception for expected Smart Campus application and domain errors."""

    status_code: int = 400
    code: str = "app_error"
    message: str = "An application error occurred."

    def __init__(
        self,
        message: Optional[str] = None,
        *,
        code: Optional[str] = None,
        status_code: Optional[int] = None,
    ) -> None:
        if message is not None:
            self.message = message
        if code is not None:
            self.code = code
        if status_code is not None:
            self.status_code = status_code
        super().__init__(self.message)


def _build_error_response(
    *,
    status_code: int,
    code: str,
    message: str,
    details: Optional[List[ValidationErrorItem]] = None,
    headers: Optional[Mapping[str, str]] = None,
) -> JSONResponse:
    """Serialize an ``ErrorResponse`` without ``None`` fields."""
    payload = ErrorResponse(
        error=ErrorBody(code=code, message=message, details=details)
    ).model_dump(exclude_none=True)
    return JSONResponse(status_code=status_code, content=payload, headers=headers)


async def app_error_handler(request: Request, exc: Exception) -> JSONResponse:
    """Render an ``AppError`` (or domain subclass) into the unified error envelope."""
    if isinstance(exc, AppError):
        return _build_error_response(
            status_code=exc.status_code,
            code=exc.code,
            message=exc.message,
        )
    return await unhandled_exception_handler(request, exc)


async def validation_exception_handler(
    request: Request, exc: Exception
) -> JSONResponse:
    """Render ``RequestValidationError`` as 422 without echoing submitted input."""
    details: List[ValidationErrorItem] = []
    if isinstance(exc, RequestValidationError):
        for err in exc.errors():
            raw_loc = err.get("loc", ())
            loc: List[str | int] = [
                part if isinstance(part, int) else str(part) for part in raw_loc
            ]
            details.append(
                ValidationErrorItem(
                    loc=loc,
                    msg=str(err.get("msg", "Invalid value.")),
                    type=str(err.get("type", "value_error")),
                )
            )
    return _build_error_response(
        status_code=422,
        code="validation_error",
        message="Request validation failed.",
        details=details,
    )


async def http_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Render ``StarletteHTTPException`` (including 404/405 routing errors)."""
    if not isinstance(exc, StarletteHTTPException):
        return await unhandled_exception_handler(request, exc)

    code = _HTTP_STATUS_CODE_MAP.get(exc.status_code, "http_error")
    if isinstance(exc.detail, str) and exc.detail.strip():
        message = exc.detail
    else:
        message = _DEFAULT_HTTP_MESSAGES.get(exc.status_code, "HTTP request error.")

    return _build_error_response(
        status_code=exc.status_code,
        code=code,
        message=message,
        headers=exc.headers,
    )


async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
    """Catch-all 500 handler that logs the traceback and hides internal details."""
    logger.exception(
        "Unhandled exception during %s %s",
        request.method,
        request.url.path,
        exc_info=exc,
    )
    return _build_error_response(
        status_code=500,
        code="internal_error",
        message="An unexpected error occurred.",
    )


def register_exception_handlers(app: FastAPI) -> None:
    """Attach all global exception handlers to the FastAPI application."""
    app.debug = False
    app.add_exception_handler(AppError, app_error_handler)
    app.add_exception_handler(RequestValidationError, validation_exception_handler)
    app.add_exception_handler(StarletteHTTPException, http_exception_handler)
    app.add_exception_handler(Exception, unhandled_exception_handler)
