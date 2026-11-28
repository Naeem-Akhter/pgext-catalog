"""Opaque keyset ("cursor") pagination.

Why not OFFSET? `OFFSET 10000` makes PostgreSQL produce and discard 10,000 rows, so page
N costs O(N); and rows inserted or deleted between requests shift every later page,
producing duplicates or gaps. A keyset cursor remembers the sort key of the last row
returned and asks for rows strictly after it, which an index answers directly.

The cursor is base64url(JSON) so clients treat it as opaque (we are free to change its
contents) and it is bound to the sort order and filters it was issued for: replaying it
against a different query is a client bug we report as 400, rather than silently
returning a confusing page.
"""

import base64
import binascii
import hashlib
import json
from typing import Any

from .errors import ApiError

CURSOR_VERSION = 1


class InvalidCursor(ApiError):
    def __init__(
        self, detail: str = "The cursor is malformed or was issued for a different query."
    ) -> None:
        super().__init__(400, detail, type_="/problems/invalid-cursor")


def query_fingerprint(**params: Any) -> str:
    canonical = json.dumps(params, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode()).hexdigest()[:12]


def encode_cursor(sort: str, key: list[Any], fingerprint: str) -> str:
    payload = {"v": CURSOR_VERSION, "s": sort, "k": key, "f": fingerprint}
    raw = json.dumps(payload, separators=(",", ":")).encode()
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def decode_cursor(cursor: str, sort: str, fingerprint: str) -> list[Any]:
    try:
        padded = cursor + "=" * (-len(cursor) % 4)
        payload = json.loads(base64.urlsafe_b64decode(padded.encode()))
    except (binascii.Error, ValueError, UnicodeDecodeError) as exc:
        raise InvalidCursor() from exc
    if (
        not isinstance(payload, dict)
        or payload.get("v") != CURSOR_VERSION
        or payload.get("s") != sort
        or payload.get("f") != fingerprint
        or not isinstance(payload.get("k"), list)
    ):
        raise InvalidCursor()
    return payload["k"]
