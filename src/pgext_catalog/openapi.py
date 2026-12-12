"""The OpenAPI document, corrected to describe what the API really sends.

FastAPI's generated document has four gaps a client generator would trip on:

* Every error body is RFC 9457 problem+json, but FastAPI documents responses as
  application/json. Responses whose schema is Problem are moved to application/problem+json.
* FastAPI documents 422 as its own HTTPValidationError shape, which this API never sends.
  It is replaced by ValidationProblem (a Problem with per-field `errors`).
* Bearer auth is listed as required on reads, which are public.
* Response headers clients rely on are undocumented: RateLimit-* and Retry-After, ETag on
  cacheable resources, and Link on paginated lists.

The result is committed as openapi.json; tests/test_contract.py fails if the two drift
apart, and CI's oasdiff step fails on a breaking change against the previous commit.
"""

import json
from typing import Any

from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi

from .errors import PROBLEM_JSON
from .schemas import ValidationProblem

REF = "#/components/schemas/{model}"


def _header(description: str, schema_type: str = "integer") -> dict[str, Any]:
    return {"description": description, "schema": {"type": schema_type}}


HEADERS = {
    "RateLimit-Limit": _header("Requests per minute allowed for this client."),
    "RateLimit-Remaining": _header("Requests left before the client is rate limited."),
    "RateLimit-Reset": _header("Seconds until another request is available."),
    "Retry-After": _header("Seconds to wait before retrying."),
    "ETag": _header("Version of this representation; send it back as If-None-Match.", "string"),
    "Link": _header('`<url>; rel="next"` when another page exists.', "string"),
}
RATE_LIMIT = ("RateLimit-Limit", "RateLimit-Remaining", "RateLimit-Reset")


def _ref(name: str) -> dict[str, str]:
    return {"$ref": f"#/components/headers/{name}"}


def build(app: FastAPI) -> dict[str, Any]:
    spec = get_openapi(
        title=app.title,
        version=app.version,
        description=app.description,
        routes=app.routes,
        tags=app.openapi_tags,
    )
    components = spec.setdefault("components", {})
    schemas = components.setdefault("schemas", {})
    for name in ("HTTPValidationError", "ValidationError"):
        schemas.pop(name, None)
    vp = ValidationProblem.model_json_schema(ref_template=REF)
    schemas.update(vp.pop("$defs", {}))
    schemas["ValidationProblem"] = vp
    components["headers"] = HEADERS
    problem_ref = REF.format(model="Problem")

    for path, operations in spec["paths"].items():
        for method, op in operations.items():
            # Reads are public; a key there only raises the rate limit. `{}` in the list
            # is OpenAPI's way of saying "no authentication" is an accepted alternative.
            if method == "get" and op.get("security"):
                op["security"] = [{}, *op["security"]]
            responses = op["responses"]
            paginated = any(p["name"] == "cursor" for p in op.get("parameters", []))
            cacheable = "304" in responses
            for status, resp in responses.items():
                if status == "422":
                    resp["description"] = "Request validation failed."
                    resp["content"] = {
                        PROBLEM_JSON: {"schema": {"$ref": REF.format(model="ValidationProblem")}}
                    }
                else:
                    content = resp.get("content", {})
                    json_body = content.get("application/json", {})
                    if json_body.get("schema", {}).get("$ref") == problem_ref:
                        resp["content"] = {PROBLEM_JSON: content.pop("application/json")}

                headers: list[str] = []
                if path.startswith("/v1/"):
                    headers += RATE_LIMIT
                if status == "429":
                    headers.append("Retry-After")
                if cacheable and status in ("200", "304"):
                    headers.append("ETag")
                if paginated and status == "200":
                    headers.append("Link")
                if headers:
                    resp["headers"] = {h: _ref(h) for h in headers}
    return spec


def install(app: FastAPI) -> None:
    def openapi() -> dict[str, Any]:
        if app.openapi_schema is None:
            app.openapi_schema = build(app)
        return app.openapi_schema

    app.openapi = openapi  # type: ignore[method-assign]


def render(app: FastAPI) -> str:
    """The committed form: stable key order and formatting, so diffs are reviewable."""
    return json.dumps(app.openapi(), indent=2, ensure_ascii=False) + "\n"
