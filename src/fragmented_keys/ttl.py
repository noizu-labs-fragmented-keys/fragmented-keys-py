"""Version-key TTL policy (FK-SPEC 2.0 section 13.8)."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Union

from fragmented_keys.errors import InvalidInputError


class NoTtl:
    """Sentinel: "no expiry" (spec ``none``). Use the :data:`NO_TTL` singleton."""

    _instance: NoTtl | None = None

    def __new__(cls) -> NoTtl:
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "NO_TTL"

    def __bool__(self) -> bool:
        return False


NO_TTL = NoTtl()

# seconds, NO_TTL (explicitly no expiry) or None (use the policy / leave as is).
Ttl = Union[int, NoTtl, None]

DEFAULT_VERSION_TTL_S = 21 * 24 * 3600  # 1814400


def check_ttl(ttl: object) -> int | NoTtl | None:
    """Validate a TTL argument: None, NO_TTL, or a non-negative int of seconds."""
    if ttl is None or isinstance(ttl, NoTtl):
        return ttl
    if isinstance(ttl, bool) or not isinstance(ttl, int) or ttl < 0:
        raise InvalidInputError(f"ttl must be a non-negative int of seconds or NO_TTL: {ttl!r}")
    return ttl


class VersionTtlPolicy:
    """Default TTL plus a static per-kind table (kind = raw tag name).

    The table is a plain in-process dict, so a lookup never touches the cache.
    Lookup order: the per-kind entry, then the default.
    """

    def __init__(
        self,
        default: int | NoTtl = DEFAULT_VERSION_TTL_S,
        kinds: Mapping[str, int | NoTtl] | None = None,
    ) -> None:
        self.default: int | NoTtl = check_ttl(default)  # type: ignore[assignment]
        self.kinds: dict[str, int | NoTtl] = {}
        self.set_kinds(kinds or {})

    def set_kinds(self, kinds: Mapping[str, int | NoTtl]) -> None:
        """Replace the whole per-kind table."""
        self.kinds = {k: check_ttl(v) for k, v in kinds.items()}  # type: ignore[misc]

    def lookup(self, kind: str) -> int | NoTtl:
        found = self.kinds.get(kind)
        return self.default if found is None else found
