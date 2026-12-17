from __future__ import annotations

import hashlib
from typing import TYPE_CHECKING

from fragmented_keys import fk2
from fragmented_keys.configuration import Configuration
from fragmented_keys.profile import Profile

if TYPE_CHECKING:
    from fragmented_keys.tag.base import BaseTag


class StandardKey:
    """A composite cache key built from multiple versioned tags.

    The final key string is an MD5 hash of the base key name combined
    with each tag's name and current version, so that any tag version
    change produces a completely different key.
    """

    def __init__(
        self,
        key: str,
        tags: list[BaseTag] | None = None,
        group_id: str = "",
        profile: Profile | str | None = None,
        ring_prefix: str | None = None,
    ) -> None:
        """*profile* selects the derivation (default: ``Configuration.get_profile()``,
        FK/1 unless changed). Under FK/2 every tag must also be an FK/2 tag, and
        *ring_prefix* (set by key rings) is the epoch tag's prefix, else the
        process default prefix applies; both are read at resolution time.
        """
        self._key = key
        self._tags: list[BaseTag] = list(tags) if tags else []
        self._group_id = group_id
        self._profile = Configuration.resolve_profile(profile)
        self._ring_prefix = ring_prefix

    @property
    def profile(self) -> Profile:
        return self._profile

    def resolve(self) -> fk2.ResolvedKey:
        """FK/2: resolve versions from storage; composite string, digest, vtags."""
        if self._profile is not Profile.FK2:
            raise ValueError("resolve() requires the FK/2 profile")
        return fk2.resolve_key(self._key, self._group_id, self._tags, self._ring_prefix)

    def get_vtags(self) -> list[str]:
        """FK/2 vtags (``name:instance@vN``) in canonical order."""
        return self.resolve().vtags

    def get_surrogate_keys(self) -> list[str]:
        """FK/2 surrogate keys (``name:instance``) in canonical order."""
        return self.resolve().surrogate_keys

    def add_tag(self, tag: BaseTag) -> None:
        self._tags.append(tag)

    # -- bulk version fetching -------------------------------------------------

    def _gather_group_versions(self) -> dict[str, float]:
        """Fetch all tag versions in bulk, grouped by cache handler.

        Tags sharing the same handler are fetched with a single
        ``get_multi`` call rather than N individual requests.

        Returns a ``{tag_name: version}`` map of the freshly-fetched
        versions. The tag objects themselves are **not** mutated, so each
        call reflects the current cache state — an external increment is
        always picked up on the next ``get_key_str`` of the same key.
        """
        groups: dict[str, list[BaseTag]] = {}
        for tag in self._tags:
            group = tag.get_cache_handler().group_name()
            if tag.delegate_cache_query(group):
                groups.setdefault(group, []).append(tag)

        versions: dict[str, float] = {}
        for group_tags in groups.values():
            keys = [t.get_tag_name() for t in group_tags]
            handler = group_tags[0].get_cache_handler()
            results = handler.get_multi(keys)
            for tag in group_tags:
                cached = results.get(tag.get_tag_name())
                if cached is not None:
                    versions[tag.get_tag_name()] = float(cached)
        return versions

    # -- key generation --------------------------------------------------------

    def get_key_str(self, hash: bool = True) -> str:
        """Build the composite key string.

        When *hash* is ``True`` (default) the key is returned as an MD5
        hex digest suitable for use as a cache key.  Pass ``False`` to
        get the raw string for debugging.
        """
        if self._profile is Profile.FK2:
            resolved = self.resolve()
            return resolved.digest if hash else resolved.composite

        versions = self._gather_group_versions()

        parts = [f"{self._key}_{self._group_id}"]
        for tag in self._tags:
            version = versions.get(tag.get_tag_name(), tag.get_tag_version())
            parts.append(f":t{tag.get_tag_name()}:v{version}")

        raw = "".join(parts)
        if not hash:
            return raw
        return hashlib.md5(raw.encode("utf-8")).hexdigest()
