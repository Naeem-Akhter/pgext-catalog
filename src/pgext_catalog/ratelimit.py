"""Token-bucket rate limiting.

Each client gets a bucket of N tokens (N = requests/minute) refilled continuously at N/60
per second; a request spends one token. Unlike fixed one-minute windows this allows short
bursts but has no "double burst" at window boundaries.

Clients are identified by verified API key, else by IP. The IP is request.client.host,
which uvicorn rewrites from X-Forwarded-For only for proxies listed in
FORWARDED_ALLOW_IPS, so the header cannot be spoofed to dodge limits.

Limitation (documented, deliberate for the MVP): buckets live in process memory, so with
K replicas a client effectively gets K x the limit. The fix is the same algorithm in
Redis (one atomic Lua script per request) or limiting at the edge proxy.
"""

import math
import threading
import time
from dataclasses import dataclass

from fastapi import Depends, Request, Response

from .auth import Principal, optional_principal
from .config import get_settings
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


def rate_limit(
    request: Request,
    response: Response,
    principal: Principal | None = Depends(optional_principal),
) -> None:
    settings = get_settings()
    if not settings.rate_limit_enabled:
        return
    if principal:
        key, limit = f"key:{principal.key_prefix}", settings.rate_limit_authenticated
    else:
        host = request.client.host if request.client else "unknown"
        key, limit = f"ip:{host}", settings.rate_limit_anonymous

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
