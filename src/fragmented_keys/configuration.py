from __future__ import annotations

import time
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING

from fragmented_keys.profile import Profile
from fragmented_keys.ttl import DEFAULT_VERSION_TTL_S, NoTtl, VersionTtlPolicy, check_ttl

if TYPE_CHECKING:
    from fragmented_keys.protocols import CacheHandler


def _system_clock_ms() -> int:
    return time.time_ns() // 1_000_000


class Configuration:
    """Global configuration for the fragmented keys library.

    FK/1 settings (default handler, global prefix) are unchanged. FK/2 is
    opt-in: call :meth:`set_profile` with ``Profile.FK2`` for a process
    default, or pass ``profile=`` to a key, tag or ring.
    """

    _default_cache_handler: CacheHandler | None = None
    _global_prefix: str | None = None
    _profile: Profile = Profile.FK1
    _epoch: int = 1
    _clock: Callable[[], int] = staticmethod(_system_clock_ms)
    _ttl_policy: VersionTtlPolicy = VersionTtlPolicy()

    # -- cache handler ---------------------------------------------------------

    @classmethod
    def set_default_cache_handler(cls, handler: CacheHandler) -> None:
        cls._default_cache_handler = handler

    @classmethod
    def get_default_cache_handler(cls) -> CacheHandler:
        if cls._default_cache_handler is None:
            raise RuntimeError(
                "No default cache handler configured. "
                "Call Configuration.set_default_cache_handler() first."
            )
        return cls._default_cache_handler

    # -- prefix ----------------------------------------------------------------

    @classmethod
    def set_global_prefix(cls, prefix: str) -> None:
        cls._global_prefix = prefix

    @classmethod
    def get_global_prefix(cls, profile: Profile | str | None = None) -> str:
        """Process default prefix.

        When never set it is ``"DefaultPrefix"`` under FK/1 (unchanged) and
        the empty string under FK/2 (spec 4.3).
        """
        if cls._global_prefix is not None:
            return cls._global_prefix
        return "" if cls.resolve_profile(profile) is Profile.FK2 else "DefaultPrefix"

    # -- profile ---------------------------------------------------------------

    @classmethod
    def set_profile(cls, profile: Profile | str) -> None:
        coerced = Profile.coerce(profile)
        assert coerced is not None
        cls._profile = coerced

    @classmethod
    def get_profile(cls) -> Profile:
        return cls._profile

    @classmethod
    def resolve_profile(cls, profile: Profile | str | None = None) -> Profile:
        """An explicit *profile* wins over the process default."""
        return Profile.coerce(profile) or cls._profile

    # -- FK/2: epoch, clock, version TTL policy -------------------------------

    @classmethod
    def set_epoch(cls, epoch: int) -> None:
        """Process epoch (spec 12.2), read at key resolution time."""
        if isinstance(epoch, bool) or not isinstance(epoch, int):
            raise TypeError("epoch must be an int")
        cls._epoch = epoch

    @classmethod
    def get_epoch(cls) -> int:
        return cls._epoch

    @classmethod
    def set_clock(cls, clock: Callable[[], int] | None) -> None:
        """Inject the wall clock (whole Unix milliseconds) used for seeds and sidecars."""
        cls._clock = staticmethod(clock or _system_clock_ms)

    @classmethod
    def now_ms(cls) -> int:
        return int(cls._clock())

    @classmethod
    def set_version_ttl_default(cls, ttl: int | NoTtl) -> None:
        """Default TTL, in seconds, of version keys (21 days); ``NO_TTL`` = never expire."""
        cls._ttl_policy.default = check_ttl(ttl)  # type: ignore[assignment]

    @classmethod
    def set_version_ttl_kinds(cls, kinds: Mapping[str, int | NoTtl]) -> None:
        """Replace the per-kind (tag name) TTL table. Cheap: a plain in-process dict."""
        cls._ttl_policy.set_kinds(kinds)

    @classmethod
    def get_version_ttl(cls, kind: str) -> int | NoTtl:
        """Effective policy TTL for a tag name: per-kind entry, else the default."""
        return cls._ttl_policy.lookup(kind)

    # -- reset -----------------------------------------------------------------

    @classmethod
    def reset(cls) -> None:
        """Reset configuration to defaults. Useful for testing."""
        cls._default_cache_handler = None
        cls._global_prefix = None
        cls._profile = Profile.FK1
        cls._epoch = 1
        cls._clock = staticmethod(_system_clock_ms)
        cls._ttl_policy = VersionTtlPolicy(DEFAULT_VERSION_TTL_S)
