"""Exceptions raised by the FK/2 profile (FK-SPEC 2.0).

Every error carries the spec / TCK error ``code`` so callers and the
conformance shim can map them without string matching.
"""

from __future__ import annotations


class FragmentedKeysError(Exception):
    """Base class for FK/2 errors."""

    code = "internal"


class InvalidInputError(FragmentedKeysError, ValueError):
    """Free text that is not UTF-8, an empty name, a bad version, ..."""

    code = "invalid_input"


class KeyRingError(FragmentedKeysError, ValueError):
    """A ring or tag spec that cannot be resolved (spec 11.5)."""

    code = "bad_request"


class ConflictError(FragmentedKeysError):
    """De-duplication found one identity with differing kind or version (6.3)."""

    code = "conflict"


class BackendUnavailableError(FragmentedKeysError):
    """A handler could not be reached (spec 14.1)."""

    code = "backend_unavailable"


class NotIntegerError(FragmentedKeysError):
    """Handler ``incr`` on a value that is not a canonical int64 (spec 13.1)."""

    code = "not_integer"


class VersionOverflowError(FragmentedKeysError):
    """Tag increment past the int64 maximum (spec 13.4)."""

    code = "overflow"
