"""API-key authentication for write endpoints.

Key format:  pgx_<prefix>_<secret>   e.g. pgx_3f9a1c2b_Jx8...   (shown once, at creation)

* The prefix is stored in clear and indexed: it identifies the key in O(1) and is safe to
  show in logs and admin UIs.
* Only SHA-256(secret) is stored. Unlike passwords, the secret is 256 bits of randomness,
  so a fast hash is fine (no brute-forcing a 2^256 space); bcrypt/argon2 would only add
  latency to every authenticated request.
* Comparison is constant-time (hmac.compare_digest) so timing cannot leak the hash.
"""

import hashlib
import hmac
import secrets
from dataclasses import dataclass

from fastapi import Depends, Request
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from .db import get_session
from .errors import ApiError
from .models import ApiKey

KEY_PREFIX = "pgx"

bearer = HTTPBearer(auto_error=False, description="API key: `Authorization: Bearer pgx_...`")


@dataclass(frozen=True)
class Principal:
    key_id: int
    key_prefix: str
    name: str


def generate_key() -> tuple[str, str, bytes]:
    """Return (full_key, prefix, sha256(secret)). Only the full key is shown to the user."""
    prefix = secrets.token_hex(4)
    secret = secrets.token_urlsafe(32)
    return f"{KEY_PREFIX}_{prefix}_{secret}", prefix, _digest(secret)


def _digest(secret: str) -> bytes:
    return hashlib.sha256(secret.encode()).digest()


def parse_key(raw: str) -> tuple[str, str] | None:
    parts = raw.split("_", 2)
    if len(parts) != 3 or parts[0] != KEY_PREFIX or len(parts[1]) != 8 or not parts[2]:
        return None
    return parts[1], parts[2]


def _unauthorized(detail: str) -> ApiError:
    return ApiError(401, detail, headers={"WWW-Authenticate": 'Bearer realm="pgext-catalog"'})


def verify_key(session: Session, raw: str) -> Principal:
    parsed = parse_key(raw)
    if parsed is None:
        raise _unauthorized("Malformed API key.")
    prefix, secret = parsed
    row = session.execute(
        select(ApiKey.id, ApiKey.name, ApiKey.key_hash).where(
            ApiKey.key_prefix == prefix, ApiKey.revoked_at.is_(None)
        )
    ).one_or_none()
    # Compare against a dummy digest when the prefix is unknown so both paths do the
    # same work.
    expected = row.key_hash if row else b"\0" * 32
    if not hmac.compare_digest(expected, _digest(secret)) or row is None:
        raise _unauthorized("Invalid or revoked API key.")
    session.execute(
        update(ApiKey)
        .where(ApiKey.id == row.id)
        # Avoid a write on every request: only touch it once a minute.
        .where(
            (ApiKey.last_used_at.is_(None))
            | (ApiKey.last_used_at < func.now() - func.make_interval(0, 0, 0, 0, 0, 1))
        )
        .values(last_used_at=func.now())
    )
    return Principal(key_id=row.id, key_prefix=prefix, name=row.name)


def optional_principal(
    request: Request,
    creds: HTTPAuthorizationCredentials | None = Depends(bearer),
    session: Session = Depends(get_session),
) -> Principal | None:
    """Reads are public, but a key sent on a read is still verified: otherwise anyone could
    claim the higher authenticated rate limit by sending a made-up key."""
    if creds is None:
        if request.headers.get("authorization"):
            raise _unauthorized("Use the Bearer scheme: 'Authorization: Bearer <key>'.")
        return None
    principal = verify_key(session, creds.credentials)
    request.state.principal = principal
    return principal


def require_principal(principal: Principal | None = Depends(optional_principal)) -> Principal:
    if principal is None:
        raise _unauthorized("This endpoint requires an API key.")
    return principal
