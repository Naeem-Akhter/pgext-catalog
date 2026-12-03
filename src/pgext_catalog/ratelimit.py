"""Rate limiting: a token bucket per client, shared by every replica through PostgreSQL.

Each client gets a bucket of N tokens (N = requests/minute) refilled continuously at N/60
per second; a request spends one token. Unlike fixed one-minute windows this allows short
bursts but has no "double burst" at window boundaries.

Clients are identified by verified API key, else by IP. The IP is request.client.host,
which uvicorn rewrites from X-Forwarded-For only for proxies listed in
FORWARDED_ALLOW_IPS, so the header cannot be spoofed to dodge limits.

Two backends with the same behaviour:

* "postgres" (default): state lives in the rate_limit_buckets table, so K replicas
  enforce one limit instead of K. See PostgresLimiter.
* "memory": per-process buckets. Fine for a single process; with K replicas a client
  effectively gets K x the limit.
"""

import math
import random
import threading
import time
from dataclasses import dataclass
from datetime import timedelta

from fastapi import Depends, Request, Response
from sqlalchemy import text
from sqlalchemy.orm import Session

from .auth import Principal, optional_principal
from .config import get_settings
from .db import get_session
from .errors import ApiError


@dataclass
class _Bucket:
    tokens: float
    updated: float


class TokenBucketLimiter:
    def __init__(self, clock=time.monotonic, max_clients: int = 100_000) -> None:
        self._buckets: dict[str, _Bucket] = {}
        self._lock = threading.Lock()  # sync endpoints run in a thread pool
        self._clock = clock
        self._max_clients = max_clients

    def hit(self, key: str, per_minute: int) -> tuple[bool, int, float]:
        """Spend one token. Returns (allowed, remaining, seconds_until_next_token)."""
        rate = per_minute / 60.0
        now = self._clock()
        with self._lock:
            bucket = self._buckets.get(key)
            if bucket is None:
                if len(self._buckets) >= self._max_clients:
                    self._evict_full(now, rate, per_minute)
                bucket = self._buckets[key] = _Bucket(tokens=per_minute, updated=now)
            bucket.tokens = min(per_minute, bucket.tokens + (now - bucket.updated) * rate)
            bucket.updated = now
            if bucket.tokens >= 1:
                bucket.tokens -= 1
                return True, int(bucket.tokens), (1 - bucket.tokens % 1) / rate
            return False, 0, (1 - bucket.tokens) / rate

    def _evict_full(self, now: float, rate: float, capacity: int) -> None:
        # A bucket that has refilled completely carries no state worth keeping.
        full = [
            k for k, b in self._buckets.items() if b.tokens + (now - b.updated) * rate >= capacity
        ]
        for k in full:
            del self._buckets[k]

    def reset(self) -> None:
        with self._lock:
            self._buckets.clear()


limiter = TokenBucketLimiter()

WINDOW = 60.0  # seconds: limits are per minute, and a full bucket holds a minute's worth

# GCRA (generic cell rate algorithm): the token bucket stored as one timestamp per client.
# Each request is worth T = 60/N seconds. `tat` ("theoretical arrival time") is when the
# bucket would be full again; a request is allowed if pushing tat forward by T keeps it
# within one window of now. Same decisions as a token bucket, but the whole check-and-spend
# is a single atomic upsert, with no read-modify-write race between replicas. When the
# WHERE fails, nothing is updated and nothing is returned: that is the "denied" signal.
_SPEND = text("""
    INSERT INTO rate_limit_buckets AS b (key, tat)
    VALUES (:key, statement_timestamp() + :t)
    ON CONFLICT (key) DO UPDATE
        SET tat = greatest(b.tat, statement_timestamp()) + :t
        WHERE greatest(b.tat, statement_timestamp()) + :t <= statement_timestamp() + :window
    RETURNING extract(epoch FROM tat - statement_timestamp())
""")
_PEEK = text(
    "SELECT extract(epoch FROM tat - statement_timestamp()) FROM rate_limit_buckets"
    " WHERE key = :key"
)
# A bucket whose tat has passed is full: its row carries no information.
_SWEEP = text("DELETE FROM rate_limit_buckets WHERE tat < statement_timestamp()")


class PostgresLimiter:
    """Shared buckets in PostgreSQL, using the database clock (one clock for all replicas).

    The upsert runs on the request's own session and is committed straight away: the row
    lock it takes must not be held for the rest of the request, or concurrent requests from
    one client would queue behind each other. Committing early also commits the earlier
    `last_used_at` touch from API-key verification, which is independent of the request.
    Cost: one statement and one commit per request, on a connection the request needs
    anyway."""

    def __init__(self, sweep_probability: float = 0.001) -> None:
        self.sweep_probability = sweep_probability

    def hit(self, session: Session, key: str, per_minute: int) -> tuple[bool, int, float]:
        """Spend one token. Returns (allowed, remaining, seconds_until_next_token)."""
        t = WINDOW / per_minute
        params = {"key": key, "t": timedelta(seconds=t), "window": timedelta(seconds=WINDOW)}
        ahead = session.execute(_SPEND, params).scalar()
        if ahead is None:  # denied: report how long until one request fits again
            ahead = session.execute(_PEEK, {"key": key}).scalar() or 0
            session.commit()
            return False, 0, max(float(ahead) + t - WINDOW, 0.0)
        if random.random() < self.sweep_probability:
            session.execute(_SWEEP)
        session.commit()
        # Tokens left = the unused part of the window, in units of T.
        available = (WINDOW - float(ahead)) / t
        remaining = math.floor(available + 1e-9)
        return True, remaining, (remaining + 1 - available) * t


pg_limiter = PostgresLimiter()


def rate_limit(
    request: Request,
    response: Response,
    principal: Principal | None = Depends(optional_principal),
    session: Session = Depends(get_session),
) -> None:
    settings = get_settings()
    if not settings.rate_limit_enabled:
        return
    if principal:
        key, limit = f"key:{principal.key_prefix}", settings.rate_limit_authenticated
    else:
        host = request.client.host if request.client else "unknown"
        key, limit = f"ip:{host}", settings.rate_limit_anonymous

    if settings.rate_limit_backend == "postgres":
        allowed, remaining, reset = pg_limiter.hit(session, key, limit)
    else:
        allowed, remaining, reset = limiter.hit(key, limit)
    # IETF draft "RateLimit header fields for HTTP".
    headers = {
        "RateLimit-Limit": str(limit),
        "RateLimit-Remaining": str(remaining),
        "RateLimit-Reset": str(math.ceil(reset)),
    }
    if not allowed:
        headers["Retry-After"] = str(math.ceil(reset))
        raise ApiError(429, f"Rate limit of {limit} requests/minute exceeded.", headers=headers)
    response.headers.update(headers)
