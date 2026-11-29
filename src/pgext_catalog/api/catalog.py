from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import RootModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from .. import repository as repo
from ..db import get_session
from ..pagination import decode_cursor, encode_cursor, query_fingerprint
from ..ratelimit import rate_limit
from ..schemas import CatalogMatrix, CategoryCount, MatrixRow
from .common import conditional_json, link_next, page_size

router = APIRouter(prefix="/v1", tags=["catalog"], dependencies=[Depends(rate_limit)])


@router.get("/categories", response_model=list[CategoryCount], summary="Categories with counts")
def categories(
    request: Request, response: Response, session: Session = Depends(get_session)
) -> Response:
    body = RootModel[list[CategoryCount]](
        [CategoryCount(category=c, count=n) for c, n in repo.list_categories(session)]
    )
    return conditional_json(request, response, body, 300)


@router.get(
    "/compatibility",
    response_model=CatalogMatrix,
    summary="Catalogue-wide compatibility matrix",
    description="One row per extension; for each PostgreSQL major, the newest version "
    "that supports it (null = not supported). Paginated by extension name.",
)
def catalog_compatibility(
    request: Request,
    response: Response,
    session: Session = Depends(get_session),
    pg: Annotated[
        list[int] | None,
        Query(description="PG majors to include as columns (repeatable). Default: all known."),
    ] = None,
    category: Annotated[str | None, Query(max_length=40)] = None,
    limit: Annotated[int | None, Query(ge=1, le=100)] = None,
    cursor: Annotated[str | None, Query(max_length=500)] = None,
) -> CatalogMatrix:
    majors = sorted({p for p in pg if 10 <= p <= 99}) if pg else repo.known_pg_majors(session)
    size = page_size(limit)
    fingerprint = query_fingerprint(pg=majors, category=category)
    after = decode_cursor(cursor, "name", fingerprint)[0] if cursor else None
    rows, last = repo.catalog_matrix(session, majors, size, after, category)
    next_cursor = encode_cursor("name", [last], fingerprint) if last else None
    link_next(request, response, next_cursor)
    response.headers["Cache-Control"] = "public, max-age=60"
    return CatalogMatrix(
        pg_majors=majors,
        items=[MatrixRow(name=n, versions=v) for n, v in rows],
        next_cursor=next_cursor,
        limit=size,
    )


health = APIRouter(tags=["ops"])


@health.get("/healthz", summary="Liveness: the process is up")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


@health.get("/readyz", summary="Readiness: the database is reachable")
def readyz(response: Response, session: Session = Depends(get_session)) -> dict[str, str]:
    try:
        session.execute(text("SELECT 1"))
    except Exception:
        response.status_code = 503
        return {"status": "unavailable"}
    return {"status": "ok"}
