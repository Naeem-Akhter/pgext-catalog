from typing import Annotated

from fastapi import APIRouter, Depends, Path, Query, Request, Response, status
from pydantic import RootModel
from sqlalchemy.orm import Session

from .. import repository as repo
from ..auth import Principal, require_principal
from ..db import get_session
from ..pagination import decode_cursor, encode_cursor, query_fingerprint
from ..ratelimit import rate_limit
from ..schemas import (
    NO_NUL,
    ExtensionCompatibility,
    ExtensionCreate,
    ExtensionDetail,
    ExtensionSummary,
    ExtensionUpdate,
    Page,
    VersionCreate,
    VersionOut,
)
from .common import conditional_json, detail_out, link_next, page_size
from .responses import BAD_BODY, BAD_CURSOR, COMMON, NOT_FOUND, NOT_MODIFIED, WRITE

router = APIRouter(
    prefix="/v1/extensions",
    tags=["extensions"],
    dependencies=[Depends(rate_limit)],
    responses=COMMON,
)

NamePath = Annotated[str, Path(pattern=r"^[a-z0-9][a-z0-9_-]{0,62}$", examples=["pg_cron"])]


@router.get(
    "",
    response_model=Page[ExtensionSummary],
    responses=BAD_CURSOR,
    summary="List and search extensions",
)
def list_extensions(
    request: Request,
    response: Response,
    session: Session = Depends(get_session),
    q: Annotated[
        str | None,
        Query(
            min_length=1,
            max_length=200,
            pattern=NO_NUL,
            description="Full-text search. Supports web-search syntax: "
            '`"exact phrase"`, `or`, `-exclude`. Results are ordered by relevance. '
            "If nothing matches, `suggestions` lists similar extension names.",
        ),
    ] = None,
    category: Annotated[
        str | None, Query(pattern=r"^[a-z][a-z0-9-]{0,39}$", examples=["observability"])
    ] = None,
    source: Annotated[str | None, Query(pattern="^(contrib|third_party)$")] = None,
    pg: Annotated[
        int | None,
        Query(ge=10, le=99, description="Only extensions with a version supporting this PG major."),
    ] = None,
    format: Annotated[
        str | None,
        Query(
            pattern="^(deb|rpm)$",
            description="Only extensions packaged in this format (for `pg`, if given).",
        ),
    ] = None,
    limit: Annotated[int | None, Query(ge=1, le=100)] = None,
    cursor: Annotated[
        str | None, Query(max_length=500, description="Opaque cursor from `next_cursor`.")
    ] = None,
) -> Page[ExtensionSummary]:
    filters = repo.ListFilters(q=q, category=category, source=source, pg=pg, format=format)
    size = page_size(limit)
    sort = "rank" if q else "name"
    fingerprint = query_fingerprint(**vars(filters))
    after = decode_cursor(cursor, sort, fingerprint) if cursor else None

    rows, next_key = repo.list_extensions(session, filters, size, after)
    next_cursor = encode_cursor(sort, next_key, fingerprint) if next_key else None
    link_next(request, response, next_cursor)
    response.headers["Cache-Control"] = "public, max-age=60"
    # Only an empty *first* page is a failed search; an empty later page is just the end.
    suggestions = repo.suggest_names(session, filters) if q and not rows and not cursor else []

    return Page[ExtensionSummary](
        items=[
            ExtensionSummary(
                name=r.extension.name,
                summary=r.extension.summary,
                category=r.extension.category,
                license=r.extension.license,
                source=r.extension.source,
                latest_version=r.latest_version,
                pg_majors=r.pg_majors,
                url=str(request.url_for("get_extension", name=r.extension.name).path),
                score=round(r.score, 4) if r.score is not None else None,
            )
            for r in rows
        ],
        next_cursor=next_cursor,
        limit=size,
        suggestions=suggestions,
    )


@router.get(
    "/{name}",
    response_model=ExtensionDetail,
    responses={**NOT_FOUND, **NOT_MODIFIED},
    summary="Get one extension with all versions and packages",
)
def get_extension(
    name: NamePath, request: Request, response: Response, session: Session = Depends(get_session)
) -> Response:
    return conditional_json(request, response, detail_out(repo.get_extension(session, name)), 300)


@router.get(
    "/{name}/versions",
    response_model=list[VersionOut],
    responses={**NOT_FOUND, **NOT_MODIFIED},
    summary="List versions, newest first",
)
def list_versions(
    name: NamePath, request: Request, response: Response, session: Session = Depends(get_session)
) -> Response:
    detail = detail_out(repo.get_extension(session, name))
    return conditional_json(request, response, RootModel[list[VersionOut]](detail.versions), 300)


@router.get(
    "/{name}/compatibility",
    response_model=ExtensionCompatibility,
    responses={**NOT_FOUND, **NOT_MODIFIED},
    summary="Version x PostgreSQL-major compatibility matrix",
)
def compatibility(
    name: NamePath, request: Request, response: Response, session: Session = Depends(get_session)
) -> Response:
    ext = repo.get_extension(session, name)
    versions = repo.ordered_versions(ext)
    support = {v.version: {s.pg_major for s in v.pg_support} for v in versions}
    majors = sorted(set().union(*support.values())) if support else []
    recommended: dict[int, str] = {}
    for v in versions:  # newest first: first hit per major wins
        for pg in support[v.version]:
            recommended.setdefault(pg, v.version)
    body = ExtensionCompatibility(
        name=ext.name,
        pg_majors=majors,
        matrix=[
            {
                "version": v.version,
                "is_latest": v.is_latest,
                "supported": {pg: pg in support[v.version] for pg in majors},
            }
            for v in versions
        ],
        recommended=dict(sorted(recommended.items())),
    )
    return conditional_json(request, response, body, 300)


# ---------- writes (API key required) ----------


@router.post(
    "",
    status_code=status.HTTP_201_CREATED,
    response_model=ExtensionDetail,
    responses={**WRITE, **BAD_BODY},
    summary="Create an extension",
)
def create_extension(
    body: ExtensionCreate,
    request: Request,
    response: Response,
    session: Session = Depends(get_session),
    _: Principal = Depends(require_principal),
) -> ExtensionDetail:
    data = body.model_dump(mode="json")
    ext = repo.create_extension(session, data)
    session.refresh(ext)
    response.headers["Location"] = str(request.url_for("get_extension", name=ext.name).path)
    response.headers["Cache-Control"] = "no-store"
    return detail_out(repo.get_extension(session, ext.name))


@router.patch(
    "/{name}",
    response_model=ExtensionDetail,
    responses={**WRITE, **NOT_FOUND, **BAD_BODY},
    summary="Update an extension",
)
def update_extension(
    name: NamePath,
    body: ExtensionUpdate,
    response: Response,
    session: Session = Depends(get_session),
    _: Principal = Depends(require_principal),
) -> ExtensionDetail:
    changes = body.model_dump(mode="json", exclude_unset=True)
    repo.update_extension(session, name, changes)
    response.headers["Cache-Control"] = "no-store"
    return detail_out(repo.get_extension(session, name))


@router.delete(
    "/{name}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={**WRITE, **NOT_FOUND},
    summary="Delete an extension and all its versions",
)
def delete_extension(
    name: NamePath,
    session: Session = Depends(get_session),
    _: Principal = Depends(require_principal),
) -> Response:
    repo.delete_extension(session, name)
    return Response(status_code=204)


@router.post(
    "/{name}/versions",
    status_code=status.HTTP_201_CREATED,
    response_model=ExtensionDetail,
    responses={**WRITE, **NOT_FOUND, **BAD_BODY},
    summary="Publish a new version",
)
def add_version(
    name: NamePath,
    body: VersionCreate,
    request: Request,
    response: Response,
    session: Session = Depends(get_session),
    _: Principal = Depends(require_principal),
) -> ExtensionDetail:
    repo.add_version(session, name, body.model_dump())
    response.headers["Location"] = str(request.url_for("list_versions", name=name).path)
    response.headers["Cache-Control"] = "no-store"
    return detail_out(repo.get_extension(session, name))


@router.delete(
    "/{name}/versions/{version}",
    status_code=status.HTTP_204_NO_CONTENT,
    responses={**WRITE, **NOT_FOUND},
    summary="Delete a version (the newest remaining one becomes latest)",
)
def delete_version(
    name: NamePath,
    version: Annotated[str, Path(pattern=r"^[0-9A-Za-z][0-9A-Za-z._+-]{0,39}$")],
    session: Session = Depends(get_session),
    _: Principal = Depends(require_principal),
) -> Response:
    repo.delete_version(session, name, version)
    return Response(status_code=204)
