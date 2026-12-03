"""Request/response models. These are the public contract and drive the OpenAPI docs.

Validation rules mirror the database CHECK constraints so clients get a precise 422 with
field locations instead of a generic constraint-violation error.
"""

from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, field_validator, model_validator

ExtensionName = Annotated[
    str,
    Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,62}$", examples=["pg_stat_statements"]),
]
Category = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,39}$", examples=["observability"])]
VersionStr = Annotated[
    str, Field(pattern=r"^[0-9A-Za-z][0-9A-Za-z._+-]{0,39}$", examples=["1.6.7"])
]
PgMajor = Annotated[int, Field(ge=10, le=99, examples=[17])]
PackageFormat = Literal["deb", "rpm"]
Source = Literal["contrib", "third_party"]
EventKind = Literal[
    "extension_created",
    "extension_updated",
    "extension_deleted",
    "version_published",
    "version_deleted",
    "latest_changed",
]


class Model(BaseModel):
    model_config = ConfigDict(from_attributes=True, extra="forbid")


# ---------- responses ----------


class PackageOut(Model):
    pg_major: int
    format: PackageFormat
    repository: str
    package_name: str


class VersionOut(Model):
    version: str
    released_on: date | None
    is_latest: bool
    pg_majors: list[int]
    packages: list[PackageOut]


class ExtensionSummary(Model):
    name: str
    summary: str
    category: str
    license: str | None
    source: Source
    latest_version: str | None
    pg_majors: list[int] = Field(description="PG majors supported by the latest version.")
    url: str = Field(description="Canonical URL of the detail resource.")
    score: float | None = Field(None, description="Search relevance; only present with q=.")


class ExtensionDetail(Model):
    name: str
    summary: str
    description: str | None
    category: str
    license: str | None
    homepage: str | None
    repository: str | None
    source: Source
    created_at: datetime
    updated_at: datetime
    latest_version: str | None
    versions: list[VersionOut]


class Page[T](Model):
    items: list[T]
    next_cursor: str | None = Field(description="Pass as ?cursor= to get the next page.")
    limit: int


class CompatibilityRow(Model):
    version: str
    is_latest: bool
    supported: dict[int, bool]


class ExtensionCompatibility(Model):
    name: str
    pg_majors: list[int]
    matrix: list[CompatibilityRow]
    recommended: dict[int, str] = Field(
        description="For each PG major, the newest version that supports it."
    )


class MatrixRow(Model):
    name: str
    versions: dict[int, str | None] = Field(
        description="PG major -> newest version supporting it (null if none)."
    )


class CatalogMatrix(Model):
    pg_majors: list[int]
    items: list[MatrixRow]
    next_cursor: str | None
    limit: int


class ChangeEvent(Model):
    id: int
    kind: EventKind
    extension: str
    version: str | None
    occurred_at: datetime = Field(description="Start time of the writing transaction.")
    data: dict = Field(
        description="Kind-specific details, e.g. `fields` for extension_updated, "
        "`is_latest` for version_published. Fetch the extension for its full state."
    )


class ChangesPage(Model):
    items: list[ChangeEvent]
    next_cursor: str | None = Field(
        description="Resume token. Unlike list pages it is also set on the last page: store "
        "it and poll with it later to receive only newer events. Null only when the feed "
        "returned nothing and no cursor was given."
    )
    has_more: bool = Field(description="True if more events are available right now.")
    limit: int


class CategoryCount(Model):
    category: str
    count: int


# ---------- requests ----------


class ExtensionCreate(Model):
    name: ExtensionName
    summary: Annotated[str, Field(min_length=1, max_length=280)]
    description: Annotated[str | None, Field(max_length=10000)] = None
    category: Category
    license: Annotated[str | None, Field(max_length=100)] = None
    homepage: HttpUrl | None = None
    repository: HttpUrl | None = None
    source: Source = "third_party"


class ExtensionUpdate(Model):
    """PATCH semantics: only fields present in the body change; null clears optional ones."""

    summary: Annotated[str | None, Field(min_length=1, max_length=280)] = None
    description: Annotated[str | None, Field(max_length=10000)] = None
    category: Category | None = None
    license: Annotated[str | None, Field(max_length=100)] = None
    homepage: HttpUrl | None = None
    repository: HttpUrl | None = None

    @model_validator(mode="after")
    def _required_not_null(self) -> "ExtensionUpdate":
        for field in ("summary", "category"):
            if field in self.model_fields_set and getattr(self, field) is None:
                raise ValueError(f"{field} cannot be null")
        return self


class PackageIn(Model):
    pg_major: PgMajor
    format: PackageFormat
    repository: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9.-]{0,39}$", examples=["pgdg-apt"])]
    package_name: Annotated[
        str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,99}$", examples=["postgresql-17-cron"])
    ]


class VersionCreate(Model):
    version: VersionStr
    released_on: date | None = None
    pg_majors: Annotated[list[PgMajor], Field(min_length=1, max_length=30)]
    latest: bool = Field(True, description="Mark as the extension's latest version.")
    packages: Annotated[list[PackageIn], Field(max_length=200)] = []

    @field_validator("pg_majors")
    @classmethod
    def _dedupe(cls, v: list[int]) -> list[int]:
        return sorted(set(v))

    @model_validator(mode="after")
    def _packages_match_support(self) -> "VersionCreate":
        unsupported = sorted({p.pg_major for p in self.packages} - set(self.pg_majors))
        if unsupported:
            raise ValueError(f"packages reference PG majors not in pg_majors: {unsupported}")
        return self
