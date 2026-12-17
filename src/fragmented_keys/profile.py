"""Derivation profiles (FK-SPEC 2.0 section 3)."""

from __future__ import annotations

import enum


class Profile(str, enum.Enum):
    """``FK1`` is the legacy float profile (default); ``FK2`` is FK-SPEC 2.0."""

    FK1 = "fk1"
    FK2 = "fk2"

    @classmethod
    def coerce(cls, value: Profile | str | None) -> Profile | None:
        if value is None or isinstance(value, Profile):
            return value
        text = str(value).lower().replace("/", "")
        try:
            return cls(text)
        except ValueError:
            raise ValueError(f"Unknown profile: {value!r} (expected 'fk1' or 'fk2')") from None
