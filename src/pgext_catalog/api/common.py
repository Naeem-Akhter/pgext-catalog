import hashlib

from fastapi import Request, Response
from pydantic import BaseModel

from ..config import get_settings
from ..models import Extension
from ..repository import ordered_versions
from ..schemas import ExtensionDetail, PackageOut, VersionOut


def detail_out(ext: Extension) -> ExtensionDetail:
    versions = [
        VersionOut(
            version=v.version,
            released_on=v.released_on,
            is_latest=v.is_latest,
            pg_majors=[s.pg_major for s in v.pg_support],
            packages=[PackageOut.model_validate(p) for p in v.packages],
        )
        for v in ordered_versions(ext)
    ]
    return ExtensionDetail(
        name=ext.name,
        summary=ext.summary,
        description=ext.description,
        category=ext.category,
        license=ext.license,
        homepage=ext.homepage,
        repository=ext.repository,
        source=ext.source,
        created_at=ext.created_at,
        updated_at=ext.updated_at,
        latest_version=next((v.version for v in versions if v.is_latest), None),
        versions=versions,
    )


def conditional_json(
    request: Request, response: Response, model: BaseModel, max_age: int
) -> Response:
    """Serve JSON with a strong ETag; answer 304 if the client already has this version.

    The ETag is a hash of the exact bytes we would send, so it is correct by construction
    (no risk of forgetting to bump a version column on some write path)."""
    body = model.model_dump_json().encode()
    etag = '"' + hashlib.sha256(body).hexdigest()[:32] + '"'
    # Carry over headers set by dependencies (e.g. RateLimit-*) onto the response we return.
    headers = dict(response.headers)
    headers.pop("content-length", None)
    headers.update({"ETag": etag, "Cache-Control": f"public, max-age={max_age}"})
    if etag_matches(request.headers.get("if-none-match", ""), etag):
        return Response(status_code=304, headers=headers)
    return Response(body, media_type="application/json", headers=headers)


def etag_matches(if_none_match: str, etag: str) -> bool:
    """If-None-Match uses *weak* comparison (RFC 9110 13.1.2): W/"x" matches "x".

    This matters in production: CDNs and proxies that compress responses (Render's edge
    does) downgrade our strong ETag to W/"...", and clients send that form back."""
    if if_none_match.strip() == "*":
        return True
    candidates = {t.strip().removeprefix("W/") for t in if_none_match.split(",")}
    return etag.removeprefix("W/") in candidates


def page_size(limit: int | None) -> int:
    s = get_settings()
    return min(limit or s.default_page_size, s.max_page_size)


def link_next(request: Request, response: Response, cursor: str | None) -> None:
    """RFC 8288 Link header, so generic HTTP clients can follow pagination too."""
    if cursor:
        url = request.url.include_query_params(cursor=cursor)
        response.headers["Link"] = f'<{url}>; rel="next"'
