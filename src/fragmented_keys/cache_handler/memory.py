from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable, Iterable

from fragmented_keys.errors import NotIntegerError
from fragmented_keys.ttl import NoTtl

_INT64_MIN = -(2**63)
_INT64_MAX = 2**63 - 1
_CANONICAL_INT = re.compile(r"\A(0|-?[1-9][0-9]*)\Z", re.ASCII)


def _system_clock_ms() -> int:
    return time.time_ns() // 1_000_000


class MemoryHandler:
    """In-memory cache handler for testing and temporary caching.

    Implements the FK/2 handler contract (FK-SPEC 2.0 section 13.1) with a
    lock, so ``set_nx`` and ``incr`` are atomic. TTLs are honoured against an
    injectable *clock* (a callable returning whole Unix milliseconds).
    """

    _cache: dict[str, str]

    def __init__(self, clock: Callable[[], int] | None = None) -> None:
        self._cache = {}
        self._expires: dict[str, int] = {}  # key -> absolute expiry, unix ms
        self._clock = clock or _system_clock_ms
        self._lock = threading.RLock()

    def group_name(self) -> str:
        return "MemoryHandler"

    # -- expiry helpers (callers hold the lock) --------------------------------

    def _live(self, key: str) -> bool:
        if key not in self._cache:
            return False
        exp = self._expires.get(key)
        if exp is not None and self._clock() >= exp:
            del self._cache[key]
            del self._expires[key]
            return False
        return True

    def _store(self, key: str, value: str, ttl: int | NoTtl | None) -> None:
        self._cache[key] = value
        if ttl is None or isinstance(ttl, NoTtl):
            self._expires.pop(key, None)
        else:
            self._expires[key] = self._clock() + int(ttl) * 1000

    # -- legacy contract --------------------------------------------------------

    def get(self, key: str) -> str | None:
        with self._lock:
            return self._cache[key] if self._live(key) else None

    def set(self, key: str, value: str, ttl: int | NoTtl | None = None) -> None:
        """Unconditional write; replaces any TTL (``None``/``NO_TTL``: no expiry)."""
        with self._lock:
            self._store(key, value, ttl)

    def get_multi(self, keys: list[str]) -> dict[str, str]:
        with self._lock:
            return {k: self._cache[k] for k in keys if self._live(k)}

    # -- FK/2 contract ----------------------------------------------------------

    def set_nx(self, key: str, value: str, ttl: int | NoTtl | None = None) -> bool:
        """Write only if the key does not exist. Returns whether it wrote."""
        with self._lock:
            if self._live(key):
                return False
            self._store(key, value, ttl)
            return True

    def incr(self, key: str, ttl: int | NoTtl | None = None) -> int:
        """Atomically add 1 to a base-10 int64 and return it.

        A missing key counts as 0. *ttl*: ``None`` leaves the TTL unchanged,
        seconds replace it, ``NO_TTL`` removes it. A value that is not a
        canonical int64, or an increment that would overflow, raises
        :class:`NotIntegerError` and changes nothing.
        """
        with self._lock:
            if self._live(key):
                raw = self._cache[key]
                if not _CANONICAL_INT.match(raw):
                    raise NotIntegerError(f"value at {key!r} is not a canonical int64")
                current = int(raw)
                if not _INT64_MIN <= current <= _INT64_MAX:
                    raise NotIntegerError(f"value at {key!r} is out of int64 range")
            else:
                current = 0
                self._expires.pop(key, None)
            if current == _INT64_MAX:
                raise NotIntegerError(f"increment of {key!r} would overflow int64")
            new = current + 1
            self._cache[key] = str(new)
            if ttl is None:
                pass
            elif isinstance(ttl, NoTtl):
                self._expires.pop(key, None)
            else:
                self._expires[key] = self._clock() + int(ttl) * 1000
            return new

    def set_multi(self, entries: Iterable[tuple[str, str, int | NoTtl | None]]) -> None:
        """Write several ``(key, value, ttl)`` entries as one atomic step."""
        with self._lock:
            for key, value, ttl in entries:
                self._store(key, value, ttl)

    def pttl(self, key: str) -> int | None:
        """Remaining TTL in milliseconds, or ``None`` if absent or without expiry."""
        with self._lock:
            if not self._live(key):
                return None
            exp = self._expires.get(key)
            return None if exp is None else exp - self._clock()

    def clear(self) -> None:
        """Clear all cached values."""
        with self._lock:
            self._cache.clear()
            self._expires.clear()
