"""Metadata sidecar (FK-SPEC 2.0 section 16, conformance level Metadata)."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

from fragmented_keys import fk2
from fragmented_keys.configuration import Configuration
from fragmented_keys.ttl import NoTtl, check_ttl

if TYPE_CHECKING:
    from fragmented_keys.key.standard import StandardKey

SIDECAR_SUFFIX = ":meta"


@dataclass(frozen=True)
class Sidecar:
    stored_at: str
    origin_request_id: str
    ttl_s: int | None


@dataclass(frozen=True)
class CachedEntry:
    """A value (``None`` on a miss) with its sidecar (``None`` when absent/unusable)."""

    value: str | None
    meta: Sidecar | None


def _json_string(text: str) -> str:
    out = ['"']
    for ch in text:
        if ch == '"':
            out.append('\\"')
        elif ch == "\\":
            out.append("\\\\")
        elif ord(ch) < 0x20:
            out.append(f"\\u{ord(ch):04x}")
        else:
            out.append(ch)
    out.append('"')
    return "".join(out)


def _rfc3339_seconds(now_ms: int) -> str:
    moment = datetime.fromtimestamp(now_ms // 1000, tz=timezone.utc)
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ")


def encode_sidecar(origin_request_id: str, ttl_s: int | None, now_ms: int | None = None) -> str:
    """Compact JSON with members in spec order (16.2)."""
    stamp = _rfc3339_seconds(Configuration.now_ms() if now_ms is None else now_ms)
    ttl = "null" if ttl_s is None else str(int(ttl_s))
    return (
        f'{{"stored_at":{_json_string(stamp)},'
        f'"origin_request_id":{_json_string(origin_request_id)},"ttl_s":{ttl}}}'
    )


def decode_sidecar(raw: str | None) -> Sidecar | None:
    """Parse a sidecar; anything unusable is "metadata absent" (16.5)."""
    if raw is None:
        return None
    try:
        obj: Any = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    stored_at, origin, ttl = obj.get("stored_at"), obj.get("origin_request_id"), obj.get("ttl_s", ...)
    if not isinstance(stored_at, str) or not isinstance(origin, str) or ttl is ...:
        return None
    if ttl is not None and (isinstance(ttl, bool) or not isinstance(ttl, int)):
        return None
    return Sidecar(stored_at, origin, ttl)


def put_with_metadata(
    key: StandardKey,
    value: str,
    *,
    origin_request_id: str,
    ttl: int | NoTtl | None = None,
    handler: Any = None,
) -> str:
    """Store *value* at the key's digest and its sidecar at ``<digest>:meta``.

    One ``set_multi`` round trip; both entries share the same TTL (16.3).
    Returns the digest.
    """
    check_ttl(ttl)
    digest = key.resolve().digest
    handler = handler or Configuration.get_default_cache_handler()
    ttl_s = None if ttl is None or isinstance(ttl, NoTtl) else int(ttl)
    sidecar = encode_sidecar(origin_request_id, ttl_s)
    fk2._call(handler, "set_multi", [(digest, value, ttl_s), (digest + SIDECAR_SUFFIX, sidecar, ttl_s)])
    return digest


def get_with_metadata(keys: Sequence[StandardKey], handler: Any = None) -> list[CachedEntry]:
    """Fetch values and sidecars for *keys* with a single ``get_multi`` (16.4)."""
    handler = handler or Configuration.get_default_cache_handler()
    digests = [k.resolve().digest for k in keys]
    wanted = [name for d in digests for name in (d, d + SIDECAR_SUFFIX)]
    found = fk2._call(handler, "get_multi", wanted) if wanted else {}
    entries: list[CachedEntry] = []
    for digest in digests:
        value = found.get(digest)
        if value is None:  # a sidecar without a value is a miss
            entries.append(CachedEntry(None, None))
        else:
            entries.append(CachedEntry(value, decode_sidecar(found.get(digest + SIDECAR_SUFFIX))))
    return entries
