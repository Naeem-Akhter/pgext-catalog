from functools import lru_cache
from typing import Literal

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All configuration comes from the environment (12-factor). Prefix: PGEXT_."""

    model_config = SettingsConfigDict(env_prefix="PGEXT_", env_file=".env", extra="ignore")

    database_url: str = "postgresql+psycopg://pgext:pgext@localhost:5433/pgext"
    db_pool_size: int = 5
    db_statement_timeout_ms: int = 5000

    # Rate limiting (token bucket, per client). Requests per minute.
    rate_limit_anonymous: int = 120
    rate_limit_authenticated: int = 600
    rate_limit_enabled: bool = True
    # "postgres": one limit shared by all replicas. "memory": per process.
    rate_limit_backend: Literal["postgres", "memory"] = "postgres"

    default_page_size: int = 20
    max_page_size: int = 100

    @field_validator("database_url")
    @classmethod
    def _use_psycopg3(cls, url: str) -> str:
        """Accept connection strings as hosting providers hand them out (Neon, Render,
        Heroku: postgres:// or postgresql://) and pin the psycopg 3 driver. Query
        parameters such as sslmode=require pass through to libpq unchanged."""
        for prefix in ("postgres://", "postgresql://"):
            if url.startswith(prefix):
                return "postgresql+psycopg://" + url.removeprefix(prefix)
        return url


@lru_cache
def get_settings() -> Settings:
    return Settings()
