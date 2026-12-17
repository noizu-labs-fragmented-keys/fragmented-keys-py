from __future__ import annotations

import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fragmented_keys.protocols import CacheHandler

from fragmented_keys import fk2
from fragmented_keys.profile import Profile
from fragmented_keys.tag.base import BaseTag
from fragmented_keys.ttl import NoTtl


class StandardTag(BaseTag):
    """A tag whose version is stored in cache and can be incremented.

    Incrementing the version causes all composite keys that include this
    tag-instance to resolve to a new cache key, effectively invalidating
    the old cached values without deleting them.

    Under the FK/2 profile (``profile=Profile.FK2``) the version is an int64
    held at ``fk2:v:<rendered tag>``; ``increment`` and ``reset_tag_version``
    are atomic, take an optional *ttl* override (seconds, or ``NO_TTL``) and
    return the new version.
    """

    def __init__(
        self,
        tag: str,
        instance: str = "",
        version: float | None = None,
        handler: CacheHandler | None = None,
        prefix: str | None = None,
        profile: Profile | str | None = None,
    ) -> None:
        super().__init__(tag, instance, version, handler, prefix, profile)

    # -- FK/2 --------------------------------------------------------------------

    def get_tag_version(self) -> float | int:
        if self._profile is Profile.FK2:
            return fk2.read_version(self)  # always fresh (13.9)
        return super().get_tag_version()

    def seed_version(self) -> int:
        """FK/2: the seeding step only (``set_nx`` then read back)."""
        return fk2.seed_version(self)

    def set_tag_version(self, version: float, update: bool = False) -> None:
        if self._profile is Profile.FK2:
            if not update:
                raise NotImplementedError("FK/2 tags do not memoize versions; use update=True")
            fk2.store_version(self, int(version))
            return
        super().set_tag_version(version, update)

    def increment(self, ttl: int | NoTtl | None = None) -> int | None:
        """Bump the version.

        FK/1: ``+0.1``, read-then-write (not atomic). FK/2: atomic, returns
        the new int version; *ttl* overrides the version-key TTL for this
        write only.
        """
        if self._profile is Profile.FK2:
            return fk2.increment(self, ttl)
        self._reject_ttl(ttl)
        current = self.get_tag_version()
        new_version = current + 0.1
        self._version = new_version
        self._store_version(new_version)
        return None

    def reset_tag_version(self, ttl: int | NoTtl | None = None) -> int | None:
        """FK/1: reset to a microtime-based value. FK/2: jump to a fresh seed (or ``incr``)."""
        if self._profile is Profile.FK2:
            return fk2.reset(self, ttl)
        self._reject_ttl(ttl)
        new_version = time.time() * 1000
        self._version = new_version
        self._store_version(new_version)
        return None
