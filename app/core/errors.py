from __future__ import annotations

import structlog
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

logger = structlog.get_logger(__name__)


class AppError(Exception):
    def __init__(
        self,
        code: str,
        http_status: int,
        message: str,
        *,
        headers: dict[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.http_status = http_status
        self.message = message
        self.headers = headers or {}


class Unauthenticated(AppError):
    def __init__(self, message: str = "Authentication required") -> None:
        super().__init__(code="unauthorized", http_status=401, message=message)


class Forbidden(AppError):
    def __init__(self, message: str = "Access forbidden") -> None:
        super().__init__(code="forbidden", http_status=403, message=message)


class NotFound(AppError):
    def __init__(self, message: str = "Resource not found") -> None:
        super().__init__(code="not_found", http_status=404, message=message)


class ValidationFailed(AppError):
    def __init__(self, message: str = "Validation failed") -> None:
        super().__init__(code="validation_error", http_status=422, message=message)


class Conflict(AppError):
    def __init__(self, message: str = "Conflict") -> None:
        super().__init__(code="conflict", http_status=409, message=message)


class PayloadTooLarge(AppError):
    def __init__(self, message: str = "Payload too large") -> None:
        super().__init__(code="payload_too_large", http_status=413, message=message)


class UnsupportedMedia(AppError):
    def __init__(self, message: str = "Unsupported media type") -> None:
        super().__init__(code="unsupported_media_type", http_status=415, message=message)


class RateLimited(AppError):
    def __init__(
        self,
        retry_after_s: int = 1,
        message: str = "Rate limit exceeded",
    ) -> None:
        self.retry_after_s = retry_after_s
        headers = {"Retry-After": str(retry_after_s)}
        super().__init__(
            code="rate_limited",
            http_status=429,
            message=message,
            headers=headers,
        )


class UpstreamUnavailable(AppError):
    def __init__(self, message: str = "Upstream service unavailable") -> None:
        super().__init__(code="upstream_unavailable", http_status=503, message=message)


def _get_request_id(request: Request) -> str:
    # 1. From request.state if set by RequestIdMiddleware
    state_req_id = getattr(request.state, "request_id", None)
    if state_req_id:
        return str(state_req_id)
    # 2. From contextvars
    ctx_req_id = structlog.contextvars.get_contextvars().get("request_id")
    if ctx_req_id:
        return str(ctx_req_id)
    # 3. From header
    header_req_id = request.headers.get("x-request-id")
    if header_req_id:
        return str(header_req_id)
    return "unknown"


def _format_error_response(
    code: str,
    message: str,
    request_id: str,
    http_status: int,
    headers: dict[str, str] | None = None,
) -> JSONResponse:
    content = {
        "error": {
            "code": code,
            "message": message,
            "request_id": request_id,
        }
    }
    return JSONResponse(status_code=http_status, content=content, headers=headers)


def register_exception_handlers(app: FastAPI) -> None:
    @app.exception_handler(AppError)
    async def app_error_handler(request: Request, exc: AppError) -> JSONResponse:
        req_id = _get_request_id(request)
        return _format_error_response(
            code=exc.code,
            message=exc.message,
            request_id=req_id,
            http_status=exc.http_status,
            headers=exc.headers,
        )

    @app.exception_handler(RequestValidationError)
    async def validation_error_handler(
        request: Request,
        exc: RequestValidationError,
    ) -> JSONResponse:
        req_id = _get_request_id(request)
        error_messages: list[str] = []
        for err in exc.errors():
            loc = " -> ".join(str(item) for item in err.get("loc", []))
            msg = err.get("msg", "Validation error")
            error_messages.append(f"{loc}: {msg}" if loc else msg)
        message = "; ".join(error_messages) if error_messages else "Request validation failed"
        return _format_error_response(
            code="validation_error",
            message=message,
            request_id=req_id,
            http_status=422,
        )

    @app.exception_handler(HTTPException)
    async def http_exception_handler(request: Request, exc: HTTPException) -> JSONResponse:
        req_id = _get_request_id(request)
        code_map = {
            401: "unauthorized",
            403: "forbidden",
            404: "not_found",
            409: "conflict",
            413: "payload_too_large",
            415: "unsupported_media_type",
            422: "validation_error",
            429: "rate_limited",
            503: "upstream_unavailable",
        }
        code = code_map.get(exc.status_code, "http_error")
        message = str(exc.detail) if exc.detail else "HTTP error"
        headers = dict(exc.headers) if exc.headers else None
        return _format_error_response(
            code=code,
            message=message,
            request_id=req_id,
            http_status=exc.status_code,
            headers=headers,
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception) -> JSONResponse:
        req_id = _get_request_id(request)
        logger.exception("unhandled_exception", error=str(exc), request_id=req_id)
        return _format_error_response(
            code="internal",
            message="Internal server error",
            request_id=req_id,
            http_status=500,
        )
