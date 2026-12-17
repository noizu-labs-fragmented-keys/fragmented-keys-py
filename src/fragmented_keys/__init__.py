"""Fragmented Key Management and Invalidation Library for use with Redis."""

from fragmented_keys.cache_handler import MemoryHandler, RedisHandler
from fragmented_keys.configuration import Configuration
from fragmented_keys.errors import (
    BackendUnavailableError,
    ConflictError,
    FragmentedKeysError,
    InvalidInputError,
    KeyRingError,
    NotIntegerError,
    VersionOverflowError,
)
from fragmented_keys.key import StandardKey
from fragmented_keys.key_ring import FragmentedKeyRing
from fragmented_keys.metadata import CachedEntry, Sidecar, get_with_metadata, put_with_metadata
from fragmented_keys.profile import Profile
from fragmented_keys.tag import ConstantTag, StandardTag
from fragmented_keys.ttl import NO_TTL, DEFAULT_VERSION_TTL_S, NoTtl

__all__ = [
    "BackendUnavailableError",
    "CachedEntry",
    "ConflictError",
    "Configuration",
    "ConstantTag",
    "DEFAULT_VERSION_TTL_S",
    "FragmentedKeyRing",
    "FragmentedKeysError",
    "InvalidInputError",
    "KeyRingError",
    "MemoryHandler",
    "NO_TTL",
    "NoTtl",
    "NotIntegerError",
    "Profile",
    "RedisHandler",
    "Sidecar",
    "StandardKey",
    "StandardTag",
    "VersionOverflowError",
    "get_with_metadata",
    "put_with_metadata",
]
