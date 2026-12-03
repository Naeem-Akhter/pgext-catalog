"""ORM mapping. The schema itself is owned by Alembic migrations (migrations/versions);
these classes mirror it so the query layer is typed. If they ever disagree, the migration wins."""

from datetime import date, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    Computed,
    Date,
    DateTime,
    Enum,
    ForeignKey,
    LargeBinary,
    SmallInteger,
    Text,
    func,
)
from sqlalchemy.dialects.postgresql import JSONB, TSVECTOR
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.types import UserDefinedType

PACKAGE_FORMATS = ("deb", "rpm")
SOURCES = ("contrib", "third_party")
EVENT_KINDS = (
    "extension_created",
    "extension_updated",
    "extension_deleted",
    "version_published",
    "version_deleted",
    "latest_changed",
)

SEARCH_EXPR = (
    "setweight(to_tsvector('simple'::regconfig, replace(name, '_', ' ')), 'A') || "
    "setweight(to_tsvector('english'::regconfig, summary), 'B') || "
    "setweight(to_tsvector('english'::regconfig, coalesce(description, '')), 'C')"
)


class Base(DeclarativeBase):
    pass


class Extension(Base):
    __tablename__ = "extensions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(Text, unique=True)
    summary: Mapped[str] = mapped_column(Text)
    description: Mapped[str | None] = mapped_column(Text)
    category: Mapped[str] = mapped_column(Text)
    license: Mapped[str | None] = mapped_column(Text)
    homepage: Mapped[str | None] = mapped_column(Text)
    repository: Mapped[str | None] = mapped_column(Text)
    source: Mapped[str] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    # Deferred: never loaded unless asked for. It is only used inside WHERE/ORDER BY, and
    # fetching a tsvector per row would multiply the bytes read by every list query.
    search: Mapped[str] = mapped_column(
        TSVECTOR, Computed(SEARCH_EXPR, persisted=True), deferred=True
    )

    versions: Mapped[list["ExtensionVersion"]] = relationship(
        back_populates="extension", cascade="all, delete-orphan", passive_deletes=True
    )


class ExtensionVersion(Base):
    __tablename__ = "extension_versions"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    extension_id: Mapped[int] = mapped_column(ForeignKey("extensions.id", ondelete="CASCADE"))
    version: Mapped[str] = mapped_column(Text)
    released_on: Mapped[date | None] = mapped_column(Date)
    is_latest: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    extension: Mapped[Extension] = relationship(back_populates="versions")
    pg_support: Mapped[list["VersionPgSupport"]] = relationship(
        cascade="all, delete-orphan", passive_deletes=True, order_by="VersionPgSupport.pg_major"
    )
    packages: Mapped[list["Package"]] = relationship(
        cascade="all, delete-orphan",
        passive_deletes=True,
        order_by="(Package.pg_major, Package.format)",
        overlaps="pg_support",
    )


class VersionPgSupport(Base):
    __tablename__ = "version_pg_support"

    version_id: Mapped[int] = mapped_column(
        ForeignKey("extension_versions.id", ondelete="CASCADE"), primary_key=True
    )
    pg_major: Mapped[int] = mapped_column(SmallInteger, primary_key=True)


class Package(Base):
    __tablename__ = "packages"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    version_id: Mapped[int] = mapped_column(ForeignKey("extension_versions.id", ondelete="CASCADE"))
    pg_major: Mapped[int] = mapped_column(SmallInteger)
    format: Mapped[str] = mapped_column(Enum(*PACKAGE_FORMATS, name="package_format"))
    repository: Mapped[str] = mapped_column(Text)
    package_name: Mapped[str] = mapped_column(Text)


class ApiKey(Base):
    __tablename__ = "api_keys"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    name: Mapped[str] = mapped_column(Text)
    key_prefix: Mapped[str] = mapped_column(Text, unique=True)
    key_hash: Mapped[bytes] = mapped_column(LargeBinary)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class XID8(UserDefinedType):
    """PostgreSQL's 64-bit transaction id. psycopg has no loader for it, so convert by hand;
    bound values are always wrapped in an explicit ::xid8 cast by the query layer."""

    cache_ok = True

    def get_col_spec(self, **kw) -> str:
        return "xid8"

    def bind_processor(self, dialect):
        return lambda value: None if value is None else str(value)

    def result_processor(self, dialect, coltype):
        return lambda value: None if value is None else int(value)


class CatalogEvent(Base):
    """Read-only from the application: rows are written by triggers (migration 0003)."""

    __tablename__ = "catalog_events"

    id: Mapped[int] = mapped_column(BigInteger, primary_key=True)
    xact_id: Mapped[int] = mapped_column(XID8)
    occurred_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    kind: Mapped[str] = mapped_column(Text)
    extension_name: Mapped[str] = mapped_column(Text)
    version: Mapped[str | None] = mapped_column(Text)
    data: Mapped[dict] = mapped_column(JSONB)
