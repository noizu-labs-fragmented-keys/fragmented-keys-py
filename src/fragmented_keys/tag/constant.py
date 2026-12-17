from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fragmented_keys.protocols import CacheHandler

from fragmented_keys import fk2
from fragmented_keys.profile import Profile
from fragmented_keys.tag.base import BaseTag
from fragmented_keys.ttl import NoTtl


class ConstantTag(BaseTag):
    """A tag with a fixed version that never changes.

    Useful for incorporating non-versionable data into composite keys.
    Calls to *increment*, *reset_tag_version*, and *set_tag_version*
    are no-ops. Under FK/2 the version is an int64 (default ``1``); under
    FK/1 it is a float (default ``1.0``).
    """

    def __init__(
        self,
        tag: str,
        instance: str = "",
        version: float | int | str | None = None,
        handler: CacheHandler | None = None,
        prefix: str | None = None,
        profile: Profile | str | None = None,
    ) -> None:
        super().__init__(tag, instance, None, handler, prefix, profile)
        if self._profile is Profile.FK2:
            self._version = 1 if version is None else fk2.coerce_version(version)
        else:
            self._version = 1.0 if version is None else version

    @property
    def is_constant(self) -> bool:
        return True

    @property
    def constant_version(self) -> int:
        assert isinstance(self._version, int)
        return self._version

    def get_tag_version(self) -> float | int:
        # Always return the fixed version; never hits cache.
        assert self._version is not None
        return self._version

    def increment(self, ttl: int | NoTtl | None = None) -> int | None:
        if self._profile is Profile.FK2:
            return self.constant_version
        self._reject_ttl(ttl)
        return None  # no-op

    def reset_tag_version(self, ttl: int | NoTtl | None = None) -> int | None:
        if self._profile is Profile.FK2:
            return self.constant_version
        self._reject_ttl(ttl)
        return None  # no-op

    def set_tag_version(self, version: float, update: bool = False) -> None:
        pass  # no-op

    def delegate_cache_query(self, group: str) -> bool:
        # Constant tags never need cache lookups for their version.
        return False
