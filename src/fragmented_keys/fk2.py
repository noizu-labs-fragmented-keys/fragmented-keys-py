"""FK/2 derivation, version storage and resolution (FK-SPEC 2.0).

Pure functions over tag objects (``fragmented_keys.tag``) and handlers; the
public classes (``StandardKey``, ``StandardTag``, ``ConstantTag``) delegate here
when their profile is ``Profile.FK2``.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from fragmented_keys.configuration import Configuration
from fragmented_keys.errors import (
    BackendUnavailableError,
    ConflictError,
    FragmentedKeysError,
    InvalidInputError,
    NotIntegerError,
    VersionOverflowError,
)
from fragmented_keys.profile import Profile
from fragmented_keys.ttl import NO_TTL, NoTtl, check_ttl

if TYPE_CHECKING:
    from fragmented_keys.tag.base import BaseTag

FK_EPOCH_MS = 1767225600000  # 2026-01-01T00:00:00Z (spec 5.3)
EPOCH_TAG_NAME = "epoch"
EPOCH_TAG_INSTANCE = "global"
INT64_MIN = -(2**63)
INT64_MAX = 2**63 - 1

_VERSION_RE = re.compile(r"\A(0|-?[1-9][0-9]*)\Z", re.ASCII)
_ENC_RE = re.compile(r"[%_:]")
_ENC_MAP = {"%": "%25", "_": "%5F", ":": "%3A"}


# -- text, versions, seeds -------------------------------------------------------


def encode(text: str) -> str:
    """Percent-encode ``%``, ``_`` and ``:`` in one pass (spec 7)."""
    return _ENC_RE.sub(lambda m: _ENC_MAP[m.group()], text)


def check_text(*texts: str) -> None:
    """Free text MUST be well-formed UTF-8; never repaired (spec 2)."""
    for text in texts:
        try:
            text.encode("utf-8")
        except UnicodeEncodeError as exc:
            raise InvalidInputError(f"text is not well-formed UTF-8: {exc}") from exc


def parse_version(text: str | None) -> int | None:
    """The int64 for a *valid version* (spec 5.2), else ``None``."""
    if text is None or not _VERSION_RE.match(text):
        return None
    value = int(text)
    return value if INT64_MIN <= value <= INT64_MAX else None


def coerce_version(value: Any) -> int:
    """A caller supplied version: an int or canonical text; floats are rejected."""
    if isinstance(value, bool) or isinstance(value, float):
        raise InvalidInputError(f"FK/2 versions are int64, not {type(value).__name__}: {value!r}")
    if isinstance(value, int):
        parsed: int | None = value if INT64_MIN <= value <= INT64_MAX else None
    elif isinstance(value, str):
        parsed = parse_version(value)
    else:
        parsed = None
    if parsed is None:
        raise InvalidInputError(f"not a valid int64 version: {value!r}")
    return parsed


def seed_for(now_ms: int) -> int:
    """``(now_ms - FK_EPOCH_MS) * 10`` (spec 5.4)."""
    return (now_ms - FK_EPOCH_MS) * 10


def render_tag(name: str, instance: str, prefix: str) -> str:
    """``enc(name)_enc(instance)_enc(prefix)`` (spec 4.4)."""
    return f"{encode(name)}_{encode(instance)}_{encode(prefix)}"


def version_key(tag: BaseTag) -> str:
    return "fk2:v:" + render_tag(tag.name, tag.instance, tag.prefix)


# -- handler access ---------------------------------------------------------------


def _call(handler: Any, op: str, *args: Any) -> Any:
    """Invoke a handler op; map "unreachable" to :class:`BackendUnavailableError`."""
    fn = getattr(handler, op, None)
    if fn is None:
        raise TypeError(
            f"{type(handler).__name__} does not implement {op!r}, required by the FK/2 handler contract"
        )
    unavailable = tuple(getattr(handler, "unavailable_errors", ()))
    try:
        return fn(*args)
    except FragmentedKeysError:
        raise
    except unavailable as exc:
        raise BackendUnavailableError(str(exc)) from exc


def _plain(ttl: int | NoTtl) -> int | None:
    """TTL for ``set`` / ``set_nx``: seconds, or None for no expiry."""
    return None if isinstance(ttl, NoTtl) else ttl


def effective_ttl(tag: BaseTag, override: int | NoTtl | None = None) -> int | NoTtl:
    """Spec 13.8: an explicit override, else the per-kind entry, else the default."""
    checked = check_ttl(override)
    return Configuration.get_version_ttl(tag.name) if checked is None else checked


# -- one tag ----------------------------------------------------------------------


def _settle(tag: BaseTag, raw: str | None) -> int:
    """Turn a stored value into a version, seeding or repairing it (13.3, 13.5)."""
    version = parse_version(raw)
    if version is not None:
        return version
    handler, key, ttl = tag.get_cache_handler(), version_key(tag), effective_ttl(tag)
    for _ in range(4):
        seed = str(seed_for(Configuration.now_ms()))
        if raw is None:
            _call(handler, "set_nx", key, seed, _plain(ttl))
        else:  # legacy / invalid value: overwrite with a plain set, never reinterpret
            _call(handler, "set", key, seed, _plain(ttl))
        raw = _call(handler, "get", key)
        version = parse_version(raw)
        if version is not None:
            return version
    raise FragmentedKeysError(f"could not resolve a valid version for {key!r}")


def read_version(tag: BaseTag) -> int:
    """Resolve one standard tag's version (spec 13.3); seeds if absent."""
    raw = _call(tag.get_cache_handler(), "get", version_key(tag))
    return _settle(tag, raw)


def seed_version(tag: BaseTag) -> int:
    """Only the seeding step of 13.3: ``set_nx`` a seed, then read back."""
    handler, key = tag.get_cache_handler(), version_key(tag)
    _call(handler, "set_nx", key, str(seed_for(Configuration.now_ms())), _plain(effective_ttl(tag)))
    return _settle(tag, _call(handler, "get", key))


def _incr_checked(tag: BaseTag, ttl: int | NoTtl) -> int:
    handler, key = tag.get_cache_handler(), version_key(tag)
    for attempt in range(2):
        try:
            return int(_call(handler, "incr", key, ttl))
        except NotIntegerError:
            if attempt:
                raise
            raw = _call(handler, "get", key)
            if parse_version(raw) is not None:
                raise VersionOverflowError(f"{key!r} is at the int64 maximum") from None
            if raw is not None:  # legacy reader rule, then repeat the incr once
                _call(handler, "set", key, str(seed_for(Configuration.now_ms())), _plain(ttl))
    raise AssertionError("unreachable")


def increment(tag: BaseTag, ttl: int | NoTtl | None = None) -> int:
    """Spec 13.4: ensure seeded, then an atomic ``incr`` carrying the TTL."""
    eff = effective_ttl(tag, ttl)
    _call(
        tag.get_cache_handler(),
        "set_nx",
        version_key(tag),
        str(seed_for(Configuration.now_ms())),
        _plain(eff),
    )
    return _incr_checked(tag, eff)


def reset(tag: BaseTag, ttl: int | NoTtl | None = None) -> int:
    """Spec 13.7: jump to a fresh seed, or ``incr``; never lowers a version."""
    eff = effective_ttl(tag, ttl)
    current = read_version(tag)
    seed = seed_for(Configuration.now_ms())
    if seed > current:
        _call(tag.get_cache_handler(), "set", version_key(tag), str(seed), _plain(eff))
        return seed
    return _incr_checked(tag, eff)


def store_version(tag: BaseTag, version: int, ttl: int | NoTtl | None = None) -> None:
    _call(tag.get_cache_handler(), "set", version_key(tag), str(coerce_version(version)), _plain(effective_ttl(tag, ttl)))


# -- keys -------------------------------------------------------------------------


@dataclass(frozen=True)
class ResolvedTag:
    name: str
    instance: str
    prefix: str
    version: int

    @property
    def vtag(self) -> str:
        return f"{self.name}:{self.instance}@v{self.version}"

    @property
    def surrogate_key(self) -> str:
        return f"{self.name}:{self.instance}"


@dataclass(frozen=True)
class ResolvedKey:
    composite: str
    digest: str
    tags: tuple[ResolvedTag, ...]

    @property
    def vtags(self) -> list[str]:
        return [t.vtag for t in self.tags]

    @property
    def surrogate_keys(self) -> list[str]:
        return [t.surrogate_key for t in self.tags]


def _sort_key(tag: BaseTag) -> tuple[bytes, bytes, bytes]:
    return (tag.name.encode("utf-8"), tag.instance.encode("utf-8"), tag.prefix.encode("utf-8"))


def canonical_tags(tags: Iterable[BaseTag], ring_prefix: str | None = None) -> list[BaseTag]:
    """Add the implicit epoch tag, sort and de-duplicate (spec 6, 12)."""
    from fragmented_keys.tag.constant import ConstantTag

    items = list(tags)
    for tag in items:
        if tag.profile is not Profile.FK2:
            raise TypeError(f"tag {tag.get_tag_name()!r} was not built for the FK/2 profile")
        check_text(tag.name, tag.instance, tag.prefix)
    if not any(t.name == EPOCH_TAG_NAME and t.instance == EPOCH_TAG_INSTANCE for t in items):
        prefix = ring_prefix if ring_prefix is not None else Configuration.get_global_prefix(Profile.FK2)
        items.append(
            ConstantTag(
                EPOCH_TAG_NAME,
                EPOCH_TAG_INSTANCE,
                version=Configuration.get_epoch(),
                prefix=prefix,
                profile=Profile.FK2,
            )
        )
    items.sort(key=_sort_key)
    out: list[BaseTag] = []
    for tag in items:
        if out and _sort_key(out[-1]) == _sort_key(tag):
            prev = out[-1]
            if prev.is_constant != tag.is_constant or (
                prev.is_constant and prev.constant_version != tag.constant_version
            ):
                raise ConflictError(
                    f"tag {tag.name}/{tag.instance}/{tag.prefix} given with differing kind or version"
                )
            continue
        out.append(tag)
    return out


def resolve_key(
    name: str,
    group_id: str,
    tags: Sequence[BaseTag],
    ring_prefix: str | None = None,
) -> ResolvedKey:
    """Derive the composite string and digest, resolving versions from storage."""
    if name == "":
        raise InvalidInputError("key name must not be empty")
    check_text(name, group_id)
    canon = canonical_tags(tags, ring_prefix)

    versions: dict[int, int] = {}  # position in canon -> version
    groups: dict[str, list[int]] = {}
    for pos, tag in enumerate(canon):
        if tag.is_constant:
            versions[pos] = tag.constant_version
        else:
            groups.setdefault(tag.get_cache_handler().group_name(), []).append(pos)
    for positions in groups.values():  # one get_multi per handler group (13.6)
        handler = canon[positions[0]].get_cache_handler()
        keys = [version_key(canon[p]) for p in positions]
        found = _call(handler, "get_multi", keys)
        for pos, key in zip(positions, keys):
            versions[pos] = _settle(canon[pos], found.get(key))

    resolved = tuple(
        ResolvedTag(t.name, t.instance, t.prefix, versions[i]) for i, t in enumerate(canon)
    )
    composite = f"fk2:{encode(name)}_{encode(group_id)}" + "".join(
        f":t{render_tag(t.name, t.instance, t.prefix)}:v{t.version}" for t in resolved
    )
    digest = hashlib.md5(composite.encode("utf-8")).hexdigest()
    return ResolvedKey(composite, digest, resolved)


__all__ = [
    "FK_EPOCH_MS",
    "NO_TTL",
    "ResolvedKey",
    "ResolvedTag",
    "canonical_tags",
    "coerce_version",
    "encode",
    "increment",
    "parse_version",
    "read_version",
    "render_tag",
    "reset",
    "resolve_key",
    "seed_for",
    "seed_version",
    "version_key",
]
