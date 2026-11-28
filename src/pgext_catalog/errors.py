"""Every error leaves the API as RFC 9457 "Problem Details" (application/problem+json).

One shape for every failure means clients write one error handler, not one per endpoint:

    {"type": "/problems/not-found", "title": "Not Found", "status": 404,
     "detail": "extension 'nope' does not exist", "instance": "/v1/extensions/nope",
     "request_id": "6f1c..."}
"""

import logging
from http import HTTPStatus
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

log = logging.getLogger(__name__)

PROBLEM_JSON = "application/problem+json"


class ApiError(Exception):
    """Raise from anywhere in request handling; rendered as a problem document."""

    def __init__(
        self,
        status: int,
        detail: str,
        *,
        type_: str | None = None,
        headers: dict[str, str] | None = None,
        extra: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(detail)
        self.status = status
        self.detail = detail
        self.type = type_ or _default_type(status)
        self.headers = headers
        self.extra = extra or {}


class NotFound(ApiError):
    def __init__(self, detail: str) -> None:
        super().__init__(404, detail, type_="/problems/not-found")


class Conflict(ApiError):
    def __init__(self, detail: str) -> None:
        super().__init__(409, detail, type_="/problems/conflict")


def _default_type(status: int) -> str:
    return {
        400: "/problems/bad-request",
        401: "/problems/unauthorized",
        403: "/problems/forbidden",
        404: "/problems/not-found",
        405: "/problems/method-not-allowed",
        409: "/problems/conflict",
        412: "/problems/precondition-failed",
        422: "/problems/validation-error",
        429: "/problems/rate-limited",
    }.get(status, "about:blank")


def problem(
    request: Request,
    status: int,
    detail: str | None,
    *,
    type_: str | None = None,
    headers: dict[str, str] | None = None,
    **extra: Any,
) -> JSONResponse:
    body: dict[str, Any] = {
        "type": type_ or _default_type(status),
        "title": HTTPStatus(status).phrase,
        "status": status,
        "detail": detail,
        "instance": request.url.path,
    }
    request_id = getattr(request.state, "request_id", None)
    if request_id:
        body["request_id"] = request_id
    body.update(extra)
    return JSONResponse(body, status_code=status, headers=headers, media_type=PROBLEM_JSON)


def install_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(ApiError)
    async def _api_error(request: Request, exc: ApiError) -> JSONResponse:
        return problem(
            request, exc.status, exc.detail, type_=exc.type, headers=exc.headers, **exc.extra
        )

    @app.exception_handler(StarletteHTTPException)
    async def _http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        detail = exc.detail if isinstance(exc.detail, str) else None
        return problem(request, exc.status_code, detail, headers=exc.headers)

    @app.exception_handler(RequestValidationError)
    async def _validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        # Machine-readable field errors: clients can map them onto form fields.
        errors = [
            {
                "location": ".".join(str(p) for p in err["loc"]),
                "message": err["msg"],
                "code": err["type"],
            }
            for err in exc.errors()
        ]
        return problem(request, 422, "Request validation failed.", errors=errors)

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception) -> JSONResponse:
        # Never leak stack traces or SQL to a public client; the request_id ties the
        # response to the full traceback in the logs.
        log.exception(
            "unhandled error", extra={"request_id": getattr(request.state, "request_id", None)}
        )
        return problem(request, 500, "An unexpected error occurred.")
