from __future__ import annotations

import time
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from fragmented_keys.protocols import CacheHandler

from fragmented_keys import fk2
from fragmented_keys.configuration import Configuration
from fragmented_keys.errors import InvalidInputError
from fragmented_keys.profile import Profile
from fragmented_keys.ttl import NoTtl


class BaseTag:
    """Base class for tag-instance version management.

    A tag represents a logical grouping whose version is stored in a cache
    backend.  Composite cache keys incorporate the tag's current version so
    that incrementing a tag automatically invalidates every key that depends
    on it.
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
        self._profile = Configuration.resolve_profile(profile)
        self._tag = tag
        self._instance = str(instance)
        self._version = version
        self._handler = handler
        # Resolved once, at construction (spec 4.3).
        self._prefix = (
            prefix if prefix is not None else Configuration.get_global_prefix(self._profile)
        )
        if self._profile is Profile.FK2:
            if tag == "":
                raise InvalidInputError("tag name must not be empty")
            fk2.check_text(self._tag, self._instance, self._prefix)

    # -- profile / identity -----------------------------------------------------

    @property
    def profile(self) -> Profile:
        return self._profile

    @property
    def name(self) -> str:
        """Raw tag name (the *kind* used by the TTL table)."""
        return self._tag

    @property
    def instance(self) -> str:
        return self._instance

    @property
    def prefix(self) -> str:
        return self._prefix

    @property
    def is_constant(self) -> bool:
        return False

    @property
    def constant_version(self) -> int:
        raise AttributeError("only constant tags carry a fixed version")

    # -- name helpers ----------------------------------------------------------

    def get_tag_name(self) -> str:
        """Return the tag's identity.

        FK/1: the cache key storing the version (``tag_instance`` + prefix).
        FK/2: the rendered tag name ``enc(name)_enc(instance)_enc(prefix)``.
        """
        if self._profile is Profile.FK2:
            return fk2.render_tag(self._tag, self._instance, self._prefix)
        return f"{self._tag}_{self._instance}{self._prefix}"

    def get_full_tag(self) -> str:
        """Return a human-readable string of tag name + current version."""
        if self._profile is Profile.FK2:
            return f"{self._tag}:{self._instance}@v{self.get_tag_version()}"
        return f"{self.get_tag_name()}@{self.get_tag_version()}"

    # -- cache handler ---------------------------------------------------------

    def get_cache_handler(self) -> CacheHandler:
        if self._handler is not None:
            return self._handler
        return Configuration.get_default_cache_handler()

    def set_cache_handler(self, handler: CacheHandler) -> None:
        self._handler = handler

    def delegate_cache_query(self, group: str) -> bool:
        """Return True if this tag's handler matches *group* (bulk-fetch)."""
        return self.get_cache_handler().group_name() == group

    # -- version persistence ---------------------------------------------------

    def _get_version(self) -> float:
        """Retrieve the version from cache, initialising if absent."""
        handler = self.get_cache_handler()
        raw = handler.get(self.get_tag_name())
        if raw is not None:
            return float(raw)
        # First access – seed with current time in ms for uniqueness.
        version = time.time() * 1000
        handler.set(self.get_tag_name(), str(version))
        return version

    def _store_version(self, version: float) -> None:
        self.get_cache_handler().set(self.get_tag_name(), str(version))

    # -- public API (overridden by subclasses) ---------------------------------

    def get_tag_version(self) -> float | int:
        if self._version is not None:
            return self._version
        self._version = self._get_version()
        return self._version

    def set_tag_version(self, version: float, update: bool = False) -> None:
        self._version = version
        if update:
            self._store_version(version)

    def increment(self, ttl: int | NoTtl | None = None) -> int | None:
        raise NotImplementedError

    def reset_tag_version(self, ttl: int | NoTtl | None = None) -> int | None:
        raise NotImplementedError

    def _reject_ttl(self, ttl: int | NoTtl | None) -> None:
        if ttl is not None:
            raise ValueError("a version TTL override requires the FK/2 profile")
