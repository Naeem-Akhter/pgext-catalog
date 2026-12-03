from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, Query, Request, Response
from pydantic import RootModel
from sqlalchemy import text
from sqlalchemy.orm import Session

from .. import repository as repo
from ..db import get_session
from ..errors import ApiError
from ..pagination import decode_cursor, encode_cursor, query_fingerprint
from ..ratelimit import rate_limit
from ..schemas import CatalogMatrix, CategoryCount, ChangeEvent, ChangesPage, EventKind, MatrixRow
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


@router.get(
    "/changes",
    response_model=ChangesPage,
    summary="Change feed: every catalogue change, oldest first",
    description="An append-only log of catalogue changes, including deletions. Page through "
    "it with `next_cursor`, then keep the last cursor and poll with it to receive only newer "
    "events. The cursor never skips an event, even one whose transaction committed late. "
    "Deleted extensions keep their history: `?extension=` works after a delete.",
)
def changes(
    request: Request,
    response: Response,
    session: Session = Depends(get_session),
    extension: Annotated[
        str | None, Query(pattern=r"^[a-z0-9][a-z0-9_-]{0,62}$", examples=["pg_cron"])
    ] = None,
    kind: EventKind | None = None,
    since: Annotated[
        datetime | None,
        Query(description="Only events at or after this time (ISO 8601, with a timezone)."),
    ] = None,
    limit: Annotated[int | None, Query(ge=1, le=100)] = None,
    cursor: Annotated[str | None, Query(max_length=500)] = None,
) -> ChangesPage:
    if since is not None and since.tzinfo is None:
        raise ApiError(422, "since must include a timezone, e.g. 2026-12-01T00:00:00Z")
    filters = repo.ChangeFilters(extension=extension, kind=kind, since=since)
    size = page_size(limit)
    fingerprint = query_fingerprint(**vars(filters))
    after = decode_cursor(cursor, "changes", fingerprint) if cursor else None
    events, has_more = repo.list_changes(session, filters, size, after)

    if events:
        next_cursor = encode_cursor("changes", [events[-1].xact_id, events[-1].id], fingerprint)
    else:
        next_cursor = cursor  # nothing new: keep polling from the same position
    link_next(request, response, next_cursor if has_more else None)
    # The tail of the feed changes with every write; keep shared caches short.
    response.headers["Cache-Control"] = "public, max-age=10"
    return ChangesPage(
        items=[
            ChangeEvent(
                id=e.id,
                kind=e.kind,
                extension=e.extension_name,
                version=e.version,
                occurred_at=e.occurred_at,
                data=e.data,
            )
            for e in events
        ],
        next_cursor=next_cursor,
        has_more=has_more,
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
