"""Request/response models. These are the public contract and drive the OpenAPI docs.

Validation rules mirror the database CHECK constraints so clients get a precise 422 with
field locations instead of a generic constraint-violation error.
"""

import re
from datetime import date, datetime
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Field,
    HttpUrl,
    field_validator,
    model_validator,
)
from pydantic_core import PydanticCustomError

# PostgreSQL text cannot hold NUL bytes. Reject them at the edge (422) instead of letting
# the driver fail mid-request (500). Free-text fields carry this pattern; the others already
# have stricter ones.
NO_NUL = r"^[^\x00]*$"

ExtensionName = Annotated[
    str,
    Field(pattern=r"^[a-z0-9][a-z0-9_-]{0,62}$", examples=["pg_stat_statements"]),
]
Category = Annotated[str, Field(pattern=r"^[a-z][a-z0-9-]{0,39}$", examples=["observability"])]
VersionStr = Annotated[
    str, Field(pattern=r"^[0-9A-Za-z][0-9A-Za-z._+-]{0,39}$", examples=["1.6.7"])
]
PgMajor = Annotated[int, Field(ge=10, le=99, examples=[17])]

# HttpUrl is published only as "format: uri", which also covers mailto: or about:blank.
# Publish the http(s) rule as a pattern, and enforce that same pattern, so the document and
# the API cannot disagree. HttpUrl still does the full parsing afterwards.
WEB_URL = r"^https?://[A-Za-z0-9]"


def _web_url_only(value: Any) -> Any:
    if isinstance(value, str) and not re.match(WEB_URL, value):
        raise PydanticCustomError("url_scheme", "URL must start with http:// or https://")
    return value


WebUrl = Annotated[
    HttpUrl,
    BeforeValidator(_web_url_only),
    Field(
        json_schema_extra={"pattern": WEB_URL}, examples=["https://github.com/citusdata/pg_cron"]
    ),
]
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
    suggestions: list[str] = Field(
        description="Up to 3 similar extension names when a `q` search finds nothing "
        '("did you mean"), best first; otherwise empty. They match the same filters. '
        "These are guesses: they are never mixed into `items`."
    )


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


# ---------- errors (RFC 9457) ----------


class Problem(BaseModel):
    """Every error body. Extension members may be added, so unknown keys are allowed."""

    model_config = ConfigDict(extra="allow")

    type: str = Field(examples=["/problems/not-found"])
    title: str = Field(examples=["Not Found"])
    status: int = Field(examples=[404])
    detail: str | None = Field(examples=["extension 'nope' does not exist"])
    instance: str = Field(examples=["/v1/extensions/nope"])
    request_id: str | None = Field(
        None, description="Also in the X-Request-ID header; quote it when reporting a problem."
    )


class FieldError(Model):
    location: str = Field(examples=["query.limit"])
    message: str
    code: str = Field(examples=["greater_than_equal"])


class ValidationProblem(Problem):
    errors: list[FieldError] = Field(
        [], description="One entry per invalid field (absent for database constraint errors)."
    )


# ---------- requests ----------


class ExtensionCreate(Model):
    name: ExtensionName
    summary: Annotated[str, Field(min_length=1, max_length=280, pattern=NO_NUL)]
    description: Annotated[str | None, Field(max_length=10000, pattern=NO_NUL)] = None
    category: Category
    license: Annotated[str | None, Field(max_length=100, pattern=NO_NUL)] = None
    homepage: WebUrl | None = None
    repository: WebUrl | None = None
    source: Source = "third_party"


class ExtensionUpdate(Model):
    """PATCH semantics: only fields present in the body change; null clears optional ones.

    summary and category may be omitted but not set to null, and the schema says so: their
    type is not nullable even though the Python default is None (meaning "not sent")."""

    summary: Annotated[  # type: ignore[assignment]
        str, Field(min_length=1, max_length=280, pattern=NO_NUL)
    ] = None
    description: Annotated[str | None, Field(max_length=10000, pattern=NO_NUL)] = None
    category: Category = None  # type: ignore[assignment]
    license: Annotated[str | None, Field(max_length=100, pattern=NO_NUL)] = None
    homepage: WebUrl | None = None
    repository: WebUrl | None = None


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
