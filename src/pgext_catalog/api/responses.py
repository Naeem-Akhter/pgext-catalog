"""Documented error responses, shared by the routers.

The OpenAPI document is the API's contract: every status code a route can return is listed
here, with the body clients will actually get (see openapi.py for the problem+json media
type). tests/test_contract.py checks real responses against it.
"""

from typing import Any

from ..schemas import Problem


def problem(description: str) -> dict[str, Any]:
    return {"model": Problem, "description": description}


# Applied to every /v1 route at router level.
COMMON: dict[int | str, dict[str, Any]] = {
    401: problem("The API key sent is malformed, unknown or revoked (also checked on reads)."),
    429: problem("Rate limit exceeded; retry after `Retry-After` seconds."),
    500: problem("Unexpected error. Quote the `request_id` when reporting it."),
}
NOT_FOUND = {404: problem("No such extension or version.")}
BAD_CURSOR = {400: problem("The cursor is malformed or was issued for a different query.")}
NOT_MODIFIED = {304: {"description": "Not modified: `If-None-Match` matched the current ETag."}}
BAD_BODY = {400: problem("The request body is not valid JSON.")}
WRITE = {
    401: problem("An API key is required: `Authorization: Bearer pgx_...`."),
    409: problem("Conflicts with existing data."),
}
