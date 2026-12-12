import logging

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import RedirectResponse

from . import __version__
from .api import catalog, extensions
from .errors import install_error_handlers
from .head import HeadAsGetMiddleware
from .observability import ObservabilityMiddleware, metrics_endpoint
from .openapi import install as install_openapi

DESCRIPTION = """
A public catalogue of **PostgreSQL extensions**: versions, supported PostgreSQL majors,
and the deb/rpm packages that ship them.

* **Reads are public.** Send an API key anyway to get a higher rate limit.
* **Writes need an API key**: `Authorization: Bearer pgx_...`.
* **Errors** are always [RFC 9457](https://www.rfc-editor.org/rfc/rfc9457) problem documents
  (`application/problem+json`).
* **Pagination** is cursor-based: follow `next_cursor` (or the `Link: rel="next"` header)
  until it is `null`.
* **Rate limits** are reported in `RateLimit-*` headers; a 429 carries `Retry-After`.
"""


def create_app() -> FastAPI:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    app = FastAPI(
        title="pgext-catalog",
        version=__version__,
        description=DESCRIPTION,
        openapi_tags=[
            {"name": "extensions", "description": "Extensions, versions and packages."},
            {"name": "catalog", "description": "Catalogue-wide views."},
            {"name": "ops", "description": "Health checks."},
        ],
    )
    install_error_handlers(app)
    install_openapi(app)
    app.include_router(extensions.router)
    app.include_router(catalog.router)
    app.include_router(catalog.health)
    app.get("/metrics", include_in_schema=False)(metrics_endpoint)

    @app.get("/", include_in_schema=False)
    def root() -> RedirectResponse:
        return RedirectResponse("/docs")

    # Public read API: any origin may read. Writes need a key, which browsers won't send
    # cross-origin without the caller explicitly adding it.
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_methods=["GET", "POST", "PATCH", "DELETE"],
        allow_headers=["Authorization", "Content-Type", "If-None-Match", "X-Request-ID"],
        expose_headers=[
            "ETag",
            "Link",
            "Location",
            "Retry-After",
            "X-Request-ID",
            "RateLimit-Limit",
            "RateLimit-Remaining",
            "RateLimit-Reset",
        ],
    )
    app.add_middleware(HeadAsGetMiddleware)
    app.add_middleware(ObservabilityMiddleware)  # outermost: sees every request
    return app


app = create_app()
