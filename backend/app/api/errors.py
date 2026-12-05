"""Consistent API error types and response envelope (SRS Sec 7.2)."""

from app.core.logging import request_id_ctx
from fastapi import HTTPException, Request, status
from fastapi.responses import JSONResponse


class APIError(HTTPException):
    """Structured error carrying a machine-readable code and HTTP status."""

    def __init__(self, status_code: int, code: str, message: str) -> None:
        super().__init__(status_code=status_code, detail=message)
        self.code = code
        self.message = message


def error_payload(code: str, message: str) -> dict[str, str]:
    """Return consistent {code, message, request_id} payload."""
    return {
        "code": code,
        "message": message,
        "request_id": request_id_ctx.get() or "unknown",
    }


async def api_error_handler(_: Request, exc: APIError) -> JSONResponse:
    return JSONResponse(
        status_code=exc.status_code,
        content=error_payload(exc.code, exc.message),
    )


async def http_exception_handler(_: Request, exc: HTTPException) -> JSONResponse:
    code_map = {
        status.HTTP_401_UNAUTHORIZED: "unauthorized",
        status.HTTP_403_FORBIDDEN: "forbidden",
        status.HTTP_404_NOT_FOUND: "not_found",
        status.HTTP_422_UNPROCESSABLE_ENTITY: "validation_error",
        status.HTTP_429_TOO_MANY_REQUESTS: "rate_limited",
    }
    return JSONResponse(
        status_code=exc.status_code,
        content=error_payload(code_map.get(exc.status_code, "http_error"), str(exc.detail)),
    )
