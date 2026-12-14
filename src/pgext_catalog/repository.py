"""All SQL lives here. Endpoints call these functions and never build queries themselves."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import REAL, and_, cast, delete, exists, func, literal, or_, select, tuple_, update
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, defer, selectinload

from .errors import ApiError, Conflict, NotFound
from .models import XID8, CatalogEvent, Extension, ExtensionVersion, Package, VersionPgSupport


@dataclass
class ListFilters:
    q: str | None = None
    category: str | None = None
    source: str | None = None
    pg: int | None = None
    format: str | None = None


@dataclass
class ListRow:
    extension: Extension
    score: float | None
    latest_version: str | None
    pg_majors: list[int]


def _tsquery(q: str):
    # Names are indexed with 'simple' and prose with 'english', so OR both parses of the
    # user's input: "statements" must match the name token and the stemmed "statement".
    # websearch_to_tsquery never raises on user input (unlike to_tsquery).
    return func.websearch_to_tsquery("simple", q).op("||")(func.websearch_to_tsquery("english", q))


def _filter_clauses(f: ListFilters) -> list[Any]:
    clauses: list[Any] = []
    if f.category:
        clauses.append(Extension.category == f.category)
    if f.source:
        clauses.append(Extension.source == f.source)
    if f.pg is not None and not f.format:
        # (With format= as well, the package check below implies this one: the composite
        # FK packages(version_id, pg_major) -> version_pg_support guarantees a package
        # for PG n exists only if that version supports PG n. Skipping it halves the
        # buffers touched for ?pg=&format=.)
        # "Is there any version of this extension that runs on PG <n>?" as a semi-join:
        # EXISTS stops at the first match and never duplicates extension rows.
        clauses.append(
            exists()
            .where(ExtensionVersion.extension_id == Extension.id)
            .where(VersionPgSupport.version_id == ExtensionVersion.id)
            .where(VersionPgSupport.pg_major == f.pg)
        )
    if f.format:
        pkg = (
            exists()
            .where(ExtensionVersion.extension_id == Extension.id)
            .where(Package.version_id == ExtensionVersion.id)
            .where(Package.format == f.format)
        )
        if f.pg is not None:
            pkg = pkg.where(Package.pg_major == f.pg)
        clauses.append(pkg)
    return clauses


def list_extensions(
    session: Session, f: ListFilters, limit: int, after: list[Any] | None
) -> tuple[list[ListRow], list[Any] | None]:
    """Return one page plus the keyset of its last row (None when there is no next page).

    Sort is by name, or by (relevance desc, name) when searching."""
    # The list view never shows the description; don't ship it from disk to Python.
    stmt = select(Extension).options(defer(Extension.description)).where(*_filter_clauses(f))

    if f.q:
        tsq = _tsquery(f.q)
        # ts_rank returns float4 ("real"). The cursor round-trips it through JSON as a
        # double, so cast the bound value back to real or equality would never match.
        rank = func.ts_rank(Extension.search, tsq).label("score")
        stmt = stmt.add_columns(rank).where(Extension.search.op("@@")(tsq))
        if after:
            r, name = after
            r = cast(literal(float(r)), REAL)
            stmt = stmt.where(or_(rank < r, and_(rank == r, Extension.name > str(name))))
        stmt = stmt.order_by(rank.desc(), Extension.name)
    else:
        stmt = stmt.add_columns(literal(None).label("score"))
        if after:
            stmt = stmt.where(Extension.name > str(after[0]))
        stmt = stmt.order_by(Extension.name)

    # Fetch one extra row: cheaper than COUNT(*) and tells us whether a next page exists.
    rows = session.execute(stmt.limit(limit + 1)).all()
    has_more = len(rows) > limit
    rows = rows[:limit]

    latest = _latest_versions(session, [ext.id for ext, _ in rows])
    page = [ListRow(ext, score, *latest.get(ext.id, (None, []))) for ext, score in rows]

    next_key = None
    if has_more and page:
        last = page[-1]
        next_key = [last.score, last.extension.name] if f.q else [last.extension.name]
    return page, next_key


def suggest_names(session: Session, f: ListFilters, limit: int = 3) -> list[str]:
    """Names that look like a search which found nothing: "postgiss", "pgcron".

    Full-text search matches whole words, so a typo matches nothing at all. `%` keeps names
    with trigram similarity >= 0.3 (the pg_trgm default) and can use the GIN index; ordering
    by similarity() alone could not. The caller's filters still apply, so searching for a
    suggestion with the same filters always finds it."""
    stmt = (
        select(Extension.name)
        .where(Extension.name.op("%")(f.q), *_filter_clauses(f))
        .order_by(func.similarity(Extension.name, f.q).desc(), Extension.name)
        .limit(limit)
    )
    return list(session.scalars(stmt))


def _latest_versions(session: Session, ids: Sequence[int]) -> dict[int, tuple[str, list[int]]]:
    """Latest version + its PG majors for a whole page in ONE query (no N+1)."""
    if not ids:
        return {}
    stmt = (
        select(
            ExtensionVersion.extension_id,
            ExtensionVersion.version,
            func.array_remove(func.array_agg(VersionPgSupport.pg_major.distinct()), None),
        )
        .outerjoin(VersionPgSupport, VersionPgSupport.version_id == ExtensionVersion.id)
        .where(ExtensionVersion.is_latest, ExtensionVersion.extension_id.in_(ids))
        .group_by(ExtensionVersion.extension_id, ExtensionVersion.version)
    )
    return {ext_id: (version, sorted(pgs)) for ext_id, version, pgs in session.execute(stmt)}


def get_extension(session: Session, name: str, *, for_update: bool = False) -> Extension:
    stmt = (
        select(Extension)
        .where(Extension.name == name)
        .options(
            selectinload(Extension.versions).selectinload(ExtensionVersion.pg_support),
            selectinload(Extension.versions).selectinload(ExtensionVersion.packages),
        )
    )
    if for_update:
        stmt = stmt.with_for_update(of=Extension)
    # Re-read rows already in the session's identity map so a write earlier in the same
    # request is reflected in the response.
    stmt = stmt.execution_options(populate_existing=True)
    ext = session.scalars(stmt).one_or_none()
    if ext is None:
        raise NotFound(f"extension '{name}' does not exist")
    return ext


def ordered_versions(ext: Extension) -> list[ExtensionVersion]:
    """Newest first. 'Newest' = publication order (like a store revision number), because
    extension version strings are not reliably comparable (1.10 vs 1.9, '18.0' vs '1.7.1')."""
    return sorted(ext.versions, key=lambda v: (v.is_latest, v.id), reverse=True)


def list_categories(session: Session) -> list[tuple[str, int]]:
    stmt = (
        select(Extension.category, func.count())
        .group_by(Extension.category)
        .order_by(Extension.category)
    )
    return [(c, n) for c, n in session.execute(stmt)]


def catalog_matrix(
    session: Session, pg_majors: list[int], limit: int, after: str | None, category: str | None
) -> tuple[list[tuple[str, dict[int, str | None]]], str | None]:
    """Rows = extensions (keyset by name), columns = PG majors, cell = newest version."""
    names_stmt = select(Extension.id, Extension.name).order_by(Extension.name).limit(limit + 1)
    if category:
        names_stmt = names_stmt.where(Extension.category == category)
    if after:
        names_stmt = names_stmt.where(Extension.name > after)
    page = session.execute(names_stmt).all()
    has_more = len(page) > limit
    page = page[:limit]
    ids = [i for i, _ in page]

    # DISTINCT ON keeps the first row per (extension, pg_major) in ORDER BY order, i.e.
    # the newest version supporting that major: one pass, no window function needed.
    cells_stmt = (
        select(ExtensionVersion.extension_id, VersionPgSupport.pg_major, ExtensionVersion.version)
        .join(VersionPgSupport, VersionPgSupport.version_id == ExtensionVersion.id)
        .where(ExtensionVersion.extension_id.in_(ids), VersionPgSupport.pg_major.in_(pg_majors))
        .ext(distinct_on(ExtensionVersion.extension_id, VersionPgSupport.pg_major))
        .order_by(
            ExtensionVersion.extension_id,
            VersionPgSupport.pg_major,
            ExtensionVersion.is_latest.desc(),
            ExtensionVersion.id.desc(),
        )
    )
    cells: dict[int, dict[int, str | None]] = {i: dict.fromkeys(pg_majors) for i in ids}
    for ext_id, pg, version in session.execute(cells_stmt) if ids else []:
        cells[ext_id][pg] = version

    rows = [(name, cells[i]) for i, name in page]
    return rows, (page[-1][1] if has_more and page else None)


def known_pg_majors(session: Session) -> list[int]:
    stmt = select(VersionPgSupport.pg_major).distinct().order_by(VersionPgSupport.pg_major)
    return list(session.scalars(stmt))


@dataclass
class ChangeFilters:
    extension: str | None = None
    kind: str | None = None
    since: datetime | None = None


def list_changes(
    session: Session, f: ChangeFilters, limit: int, after: list[Any] | None
) -> tuple[list[CatalogEvent], bool]:
    """One page of the change feed in (xact_id, id) order, plus whether more rows follow.

    Why not just `WHERE id > $last`? Identity values are handed out when a row is inserted,
    not when its transaction commits. If transaction A takes id 10 and commits after B took
    id 11, a client that read 11 while A was still open resumes after 11 and never sees 10.

    Instead, only transactions older than every still-running one are shown:
    xact_id < pg_snapshot_xmin(pg_current_snapshot()). Any transaction that has not
    committed yet has xact_id >= that horizon, and so does every transaction that starts
    later, so nothing can ever appear *behind* a cursor. The cost is latency: an event
    waits until older open transactions finish (writes here last milliseconds).

    A transaction also sees its own events (pg_current_xact_id_if_assigned), as with any
    other write. API reads never write, so for them that clause is always NULL."""
    horizon = func.pg_snapshot_xmin(func.pg_current_snapshot())
    stmt = select(CatalogEvent).where(
        or_(
            CatalogEvent.xact_id < horizon,
            CatalogEvent.xact_id == func.pg_current_xact_id_if_assigned(),
        )
    )
    if f.extension:
        stmt = stmt.where(CatalogEvent.extension_name == f.extension)
    if f.kind:
        stmt = stmt.where(CatalogEvent.kind == f.kind)
    if f.since:
        stmt = stmt.where(CatalogEvent.occurred_at >= f.since)
    if after:
        xact_id, event_id = after
        # Row-value comparison: one index range condition on (xact_id, id).
        stmt = stmt.where(
            tuple_(CatalogEvent.xact_id, CatalogEvent.id)
            > tuple_(cast(literal(str(xact_id)), XID8), literal(int(event_id)))
        )
    stmt = stmt.order_by(CatalogEvent.xact_id, CatalogEvent.id).limit(limit + 1)
    rows = list(session.scalars(stmt))
    return rows[:limit], len(rows) > limit


# ---------- writes ----------


def create_extension(session: Session, data: dict[str, Any]) -> Extension:
    ext = Extension(**data)
    session.add(ext)
    _flush(session, f"extension '{data['name']}' already exists")
    return ext


def update_extension(session: Session, name: str, changes: dict[str, Any]) -> Extension:
    ext = get_extension(session, name, for_update=True)
    for key, value in changes.items():
        setattr(ext, key, value)
    _flush(session)
    session.refresh(ext)  # pick up trigger-maintained updated_at
    return ext


def delete_extension(session: Session, name: str) -> None:
    ext = get_extension(session, name, for_update=True)
    # One DELETE; versions, PG support and packages go with it via ON DELETE CASCADE.
    # session.delete(ext) would first delete every loaded child row by row, and the change
    # log would record that as a string of separate version deletions.
    session.execute(delete(Extension).where(Extension.id == ext.id))
    session.expunge_all()


def add_version(session: Session, name: str, data: dict[str, Any]) -> ExtensionVersion:
    # Row lock on the parent serialises concurrent publishes for the same extension, so
    # the "clear old latest / set new latest" pair cannot interleave.
    ext = get_extension(session, name, for_update=True)
    if data["latest"]:
        session.execute(
            update(ExtensionVersion)
            .where(ExtensionVersion.extension_id == ext.id, ExtensionVersion.is_latest)
            .values(is_latest=False)
        )
    version = ExtensionVersion(
        extension_id=ext.id,
        version=data["version"],
        released_on=data.get("released_on"),
        is_latest=data["latest"],
    )
    session.add(version)
    _flush(session, f"version '{data['version']}' of '{name}' already exists")
    session.add_all(
        VersionPgSupport(version_id=version.id, pg_major=pg) for pg in data["pg_majors"]
    )
    _flush(session)
    session.add_all(Package(version_id=version.id, **p) for p in data["packages"])
    _flush(session, "duplicate package for the same PG major, format and repository")
    # Bump the parent so its updated_at (and ETag) reflect the new version.
    ext.updated_at = func.now()
    _flush(session)
    session.expire(ext)
    return version


def delete_version(session: Session, name: str, version: str) -> None:
    ext = get_extension(session, name, for_update=True)
    target = next((v for v in ext.versions if v.version == version), None)
    if target is None:
        raise NotFound(f"version '{version}' of '{name}' does not exist")
    was_latest = target.is_latest
    session.delete(target)
    _flush(session)
    if was_latest:
        # Promote the most recently published remaining version.
        newest = session.scalars(
            select(ExtensionVersion)
            .where(ExtensionVersion.extension_id == ext.id)
            .order_by(ExtensionVersion.id.desc())
            .limit(1)
        ).first()
        if newest:
            newest.is_latest = True
    ext.updated_at = func.now()
    _flush(session)


def _flush(session: Session, conflict_detail: str = "conflicting write") -> None:
    """Translate constraint violations into API errors. The database is the final
    authority on uniqueness: checking first and inserting second would race."""
    try:
        session.flush()
    except IntegrityError as exc:
        session.rollback()
        sqlstate = getattr(exc.orig, "sqlstate", None)
        if sqlstate == "23505":  # unique_violation
            raise Conflict(conflict_detail) from exc
        diag = getattr(exc.orig, "diag", None)
        constraint = getattr(diag, "constraint_name", None)
        raise ApiError(
            422,
            f"violates constraint {constraint!r}" if constraint else "constraint violation",
        ) from exc
