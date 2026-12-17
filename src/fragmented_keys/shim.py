"""Conformance shim for the FK TCK (``spec/tck/PROTOCOL.md``, protocol fk-tck/1).

A small test-only program that wraps this library so the language-neutral
runner can drive it over stdin/stdout (JSON Lines). It is not a database
driver and not part of the supported API::

    python -m fragmented_keys.shim      # or the ``fk-shim`` console script
"""

from __future__ import annotations

import json
import sys
import threading
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any, TextIO

from fragmented_keys import fk2
from fragmented_keys.cache_handler import MemoryHandler, RedisHandler
from fragmented_keys.configuration import Configuration
from fragmented_keys.errors import (
    BackendUnavailableError,
    FragmentedKeysError,
    InvalidInputError,
)
from fragmented_keys.key.standard import StandardKey
from fragmented_keys.key_ring import FragmentedKeyRing
from fragmented_keys.metadata import get_with_metadata, put_with_metadata
from fragmented_keys.profile import Profile
from fragmented_keys.tag.constant import ConstantTag
from fragmented_keys.tag.standard import StandardTag
from fragmented_keys.ttl import NO_TTL

PROTOCOL = "fk-tck/1"
_STAT_NAMES = ("get", "set", "set_nx", "incr", "get_multi", "set_multi")


class ShimError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class Store:
    """A handler wrapper adding call stats and fault injection (shim-only)."""

    def __init__(self, name: str, inner: Any) -> None:
        self.name = name
        self.inner = inner
        self.down = False
        self.stats: dict[str, int] = dict.fromkeys(_STAT_NAMES, 0)
        self._lock = threading.Lock()
        if hasattr(inner, "unavailable_errors"):
            self.unavailable_errors = inner.unavailable_errors

    def group_name(self) -> str:
        return self.name

    def _enter(self, op: str) -> None:
        with self._lock:
            self.stats[op] += 1
            if self.down:
                raise BackendUnavailableError(f"handler {self.name!r} is down")

    def get(self, key: str) -> str | None:
        self._enter("get")
        return self.inner.get(key)

    def set(self, key: str, value: str, ttl: Any = None) -> None:
        self._enter("set")
        self.inner.set(key, value, ttl)

    def get_multi(self, keys: list[str]) -> dict[str, str]:
        self._enter("get_multi")
        return self.inner.get_multi(keys)

    def set_nx(self, key: str, value: str, ttl: Any = None) -> bool:
        self._enter("set_nx")
        return self.inner.set_nx(key, value, ttl)

    def incr(self, key: str, ttl: Any = None) -> int:
        self._enter("incr")
        return self.inner.incr(key, ttl)

    def set_multi(self, entries: Any) -> None:
        self._enter("set_multi")
        self.inner.set_multi(entries)


def _ttl(value: Any) -> Any:
    """Protocol ttl: non-negative integer seconds or the string ``"none"``."""
    if value == "none":
        return NO_TTL
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    raise ShimError("bad_request", 'ttl must be a non-negative integer or "none"')


class Shim:
    def __init__(self) -> None:
        self.clock_ms: int | None = None
        self.reset()

    # -- state ---------------------------------------------------------------------

    def now_ms(self) -> int:
        if self.clock_ms is not None:
            return self.clock_ms
        return time.time_ns() // 1_000_000

    def reset(self) -> None:
        self.clock_ms = None
        Configuration.reset()
        Configuration.set_clock(self.now_ms)
        Configuration.set_global_prefix("")
        self.profile = Profile.FK2
        self.stores: dict[str, Store] = {}
        self.tags: dict[str, Any] = {}
        self.keys: dict[str, StandardKey] = {}
        self.rings: dict[str, tuple[str, FragmentedKeyRing]] = {}
        self.stores["default"] = Store("default", MemoryHandler(clock=self.now_ms))
        self._fk1_handler = MemoryHandler(clock=self.now_ms)
        Configuration.set_default_cache_handler(self.stores["default"])  # type: ignore[arg-type]

    def store(self, p: dict[str, Any]) -> Store:
        name = p.get("handler") or "default"
        found = self.stores.get(name)
        if found is None:
            raise ShimError("unknown_ref", f"no handler {name!r}")
        return found

    def _tag(self, name: str) -> Any:
        if name not in self.tags:
            raise ShimError("unknown_ref", f"no tag {name!r}")
        return self.tags[name]

    def _key(self, name: str) -> StandardKey:
        if name not in self.keys:
            raise ShimError("unknown_ref", f"no key {name!r}")
        return self.keys[name]

    # -- helpers ----------------------------------------------------------------------

    def _handler_for(self, name: str | None) -> Any:
        if name is None:
            return None
        if name not in self.stores:
            raise ShimError("unknown_ref", f"no handler {name!r}")
        return self.stores[name]

    @staticmethod
    def _need(p: dict[str, Any], key: str) -> Any:
        if key not in p or p[key] is None:
            raise ShimError("bad_request", f"missing {key!r}")
        return p[key]

    def _require_fk2(self, op: str) -> None:
        if self.profile is not Profile.FK2:
            raise ShimError("unsupported", f"{op} is not available under FK/1")

    def _new_tag(self, p: dict[str, Any], constant: bool) -> Any:
        name = self._need(p, "name")
        instance = p.get("instance", "")
        prefix = p.get("prefix")
        handler = self._handler_for(p.get("handler"))
        if self.profile is Profile.FK1:
            if "version_text" not in p:
                raise ShimError("unsupported", "FK/1 tags need version_text")
            text = p["version_text"]
            cls = ConstantTag if constant else StandardTag
            return cls(
                name,
                instance,
                version=text,  # type: ignore[arg-type]  # FK/1 spelling is pinned as text
                handler=handler or self._fk1_handler,
                prefix=prefix,
                profile=Profile.FK1,
            )
        if constant:
            tag = ConstantTag(
                name, instance, version=p.get("version"), handler=handler, prefix=prefix, profile=Profile.FK2
            )
        else:
            tag = StandardTag(name, instance, handler=handler, prefix=prefix, profile=Profile.FK2)
        return tag

    # -- dispatch -------------------------------------------------------------------------

    def handle(self, op: str, p: dict[str, Any]) -> Any:  # noqa: C901 - flat op table
        fn: Callable[[dict[str, Any]], Any] | None = getattr(self, "op_" + op.replace(".", "_"), None)
        if fn is None:
            raise ShimError("unsupported", f"unknown op {op!r}")
        return fn(p)

    # session
    def op_hello(self, p: dict[str, Any]) -> Any:
        try:
            from importlib.metadata import version

            ver = version("fragmented-keys")
        except Exception:  # noqa: BLE001
            ver = "dev"
        return {
            "implementation": "fragmented-keys-py",
            "version": ver,
            "protocol": PROTOCOL,
            "profiles": {"fk2": ["core", "storage", "metadata"], "fk1": ["core"]},
            "stores": ["memory", "redis"],
        }

    def op_reset(self, p: dict[str, Any]) -> Any:
        self.reset()

    def op_bye(self, p: dict[str, Any]) -> Any:
        return None

    def op_profile_set(self, p: dict[str, Any]) -> Any:
        try:
            self.profile = Profile(self._need(p, "profile"))
        except ValueError:
            raise ShimError("unsupported", f"profile {p.get('profile')!r}") from None

    def op_clock_set(self, p: dict[str, Any]) -> Any:
        if "ms" in p and p["ms"] is not None:
            self.clock_ms = int(p["ms"])
        else:
            try:
                moment = datetime.fromisoformat(str(self._need(p, "iso")).replace("Z", "+00:00"))
            except ValueError as exc:
                raise ShimError("bad_request", f"bad iso time: {exc}") from exc
            self.clock_ms = _epoch_ms(moment)

    def op_config_set(self, p: dict[str, Any]) -> Any:
        if p.get("prefix") is not None:
            Configuration.set_global_prefix(p["prefix"])
        if p.get("epoch") is not None:
            Configuration.set_epoch(int(p["epoch"]))
        if p.get("version_ttl_default") is not None:
            Configuration.set_version_ttl_default(_ttl(p["version_ttl_default"]))
        if isinstance(p.get("version_ttl_kinds"), dict):
            Configuration.set_version_ttl_kinds({k: _ttl(v) for k, v in p["version_ttl_kinds"].items()})

    # stores
    def op_store_use(self, p: dict[str, Any]) -> Any:
        name = p.get("name") or "default"
        kind = self._need(p, "kind")
        if kind == "memory":
            inner: Any = MemoryHandler(clock=self.now_ms)
        elif kind == "redis":
            from redis import Redis

            host, _, port = str(self._need(p, "addr")).rpartition(":")
            client = Redis(host=host or "127.0.0.1", port=int(port), db=int(p.get("db", 15)), decode_responses=True)
            flush = p.get("flush", True)
            if not isinstance(flush, bool):
                raise ShimError("bad_request", "flush must be a boolean")
            try:
                if flush:
                    client.flushdb()
                else:
                    client.ping()
            except Exception as exc:  # noqa: BLE001
                raise ShimError("backend_unavailable", str(exc)) from exc
            inner = RedisHandler(client)
        else:
            raise ShimError("unsupported", f"store kind {kind!r}")
        self.stores[name] = Store(name, inner)
        if name == "default":
            Configuration.set_default_cache_handler(self.stores[name])  # type: ignore[arg-type]

    def op_store_set(self, p: dict[str, Any]) -> Any:
        ttl = _ttl(p["ttl_s"]) if p.get("ttl_s") is not None else None
        self.store(p).set(self._need(p, "key"), self._need(p, "value"), ttl)

    def op_store_get(self, p: dict[str, Any]) -> Any:
        return self.store(p).get(self._need(p, "key"))

    def op_store_get_multi(self, p: dict[str, Any]) -> Any:
        return self.store(p).get_multi(list(self._need(p, "keys")))

    def op_store_set_nx(self, p: dict[str, Any]) -> Any:
        ttl = _ttl(p["ttl_s"]) if p.get("ttl_s") is not None else None
        return self.store(p).set_nx(self._need(p, "key"), self._need(p, "value"), ttl)

    def op_store_incr(self, p: dict[str, Any]) -> Any:
        ttl = _ttl(p["ttl_s"]) if p.get("ttl_s") is not None else None
        return str(self.store(p).incr(self._need(p, "key"), ttl))

    def op_store_raw_get(self, p: dict[str, Any]) -> Any:
        return self.store(p).inner.get(self._need(p, "key"))

    def op_store_raw_set(self, p: dict[str, Any]) -> Any:
        self.store(p).inner.set(self._need(p, "key"), self._need(p, "value"), None)

    def op_store_raw_ttl(self, p: dict[str, Any]) -> Any:
        return self.store(p).inner.pttl(self._need(p, "key"))

    def op_store_stats(self, p: dict[str, Any]) -> Any:
        return dict(self.store(p).stats)

    def op_store_stats_reset(self, p: dict[str, Any]) -> Any:
        targets = [self.store(p)] if p.get("handler") else list(self.stores.values())
        for s in targets:
            s.stats = dict.fromkeys(_STAT_NAMES, 0)

    def op_store_fault(self, p: dict[str, Any]) -> Any:
        self.store(p).down = bool(p.get("down"))

    # tags
    def op_tag_standard(self, p: dict[str, Any]) -> Any:
        return self._define_tag(p, constant=False)

    def op_tag_constant(self, p: dict[str, Any]) -> Any:
        return self._define_tag(p, constant=True)

    def op_tag_epoch(self, p: dict[str, Any]) -> Any:
        self._require_fk2("tag.epoch")
        q = dict(p)
        q["name"], q["instance"] = fk2.EPOCH_TAG_NAME, fk2.EPOCH_TAG_INSTANCE
        if q.get("version") is None:
            q["version"] = Configuration.get_epoch()
        return self._define_tag(q, constant=True)

    def _define_tag(self, p: dict[str, Any], constant: bool) -> Any:
        tag = self._new_tag(p, constant)
        self.tags[self._need(p, "ref")] = tag
        return {"rendered": tag.get_tag_name()}

    def op_tag_version(self, p: dict[str, Any]) -> Any:
        self._require_fk2("tag.version")
        return str(self._tag(self._need(p, "tag")).get_tag_version())

    def op_tag_increment(self, p: dict[str, Any]) -> Any:
        self._require_fk2("tag.increment")
        ttl = _ttl(p["ttl"]) if p.get("ttl") is not None else None
        return str(self._tag(self._need(p, "tag")).increment(ttl=ttl))

    def op_tag_reset(self, p: dict[str, Any]) -> Any:
        self._require_fk2("tag.reset")
        ttl = _ttl(p["ttl"]) if p.get("ttl") is not None else None
        return str(self._tag(self._need(p, "tag")).reset_tag_version(ttl=ttl))

    def op_tag_seed(self, p: dict[str, Any]) -> Any:
        self._require_fk2("tag.seed")
        tag = self._tag(self._need(p, "tag"))
        if tag.is_constant:
            return str(tag.constant_version)
        if p.get("plant") is not None:  # a concurrent seeder that won the race
            tag.get_cache_handler().inner.set(fk2.version_key(tag), p["plant"], None)
        return str(tag.seed_version())

    def op_tag_increment_parallel(self, p: dict[str, Any]) -> Any:
        self._require_fk2("tag.increment_parallel")
        tag, times = self._tag(self._need(p, "tag")), int(self._need(p, "times"))

        def work() -> None:
            for _ in range(times):
                tag.increment()

        _parallel(int(self._need(p, "workers")), work)

    def op_tag_version_parallel(self, p: dict[str, Any]) -> Any:
        self._require_fk2("tag.version_parallel")
        tag = self._tag(self._need(p, "tag"))
        seen: set[Any] = set()
        guard = threading.Lock()

        def work() -> None:
            version = tag.get_tag_version()
            with guard:
                seen.add(version)

        _parallel(int(self._need(p, "workers")), work)
        return {"distinct": len(seen)}

    # keys and rings
    def op_key_new(self, p: dict[str, Any]) -> Any:
        tags = [self._tag(r) for r in self._need(p, "tags")]
        self.keys[self._need(p, "ref")] = StandardKey(
            self._need(p, "name"), tags, p.get("group", ""), profile=self.profile
        )
        return {}

    def op_key_raw(self, p: dict[str, Any]) -> Any:
        return self._key(self._need(p, "key")).get_key_str(hash=False)

    def op_key_digest(self, p: dict[str, Any]) -> Any:
        return self._key(self._need(p, "key")).get_key_str()

    def op_key_vtags(self, p: dict[str, Any]) -> Any:
        self._require_fk2("key.vtags")
        resolved = self._key(self._need(p, "key")).resolve()
        return {"vtags": resolved.vtags, "surrogate_keys": resolved.surrogate_keys}

    def op_ring_define(self, p: dict[str, Any]) -> Any:
        self._require_fk2("ring.define")
        defaults = p.get("defaults") or {}
        ring = FragmentedKeyRing(
            default_cache_handler=defaults.get("handler") or "default",
            cache_handlers=self.stores,  # type: ignore[arg-type]  # live: store.use is seen later
            default_prefix=defaults.get("prefix"),
            profile=Profile.FK2,
        )
        name = self._need(p, "name")
        params: list[dict[str, Any]] = []
        for spec in p.get("tags") or []:
            entry: dict[str, Any] = {"tag": self._need(spec, "name"), "type": spec.get("kind", "standard")}
            for src, dst in (("instance", "instance"), ("version", "version"), ("prefix", "prefix"), ("handler", "cache_handler")):
                if spec.get(src) is not None:
                    entry[dst] = spec[src]
            if entry["tag"] == "":
                raise InvalidInputError("ring tag names must be non-empty")
            params.append(entry)
        ring.define_key(name, params)  # raises invalid_input on duplicate names
        self.rings[self._need(p, "ring")] = (name, ring)
        return {}

    def op_ring_key(self, p: dict[str, Any]) -> Any:
        self._require_fk2("ring.key")
        rname = self._need(p, "ring")
        if rname not in self.rings:
            raise ShimError("unknown_ref", f"no ring {rname!r}")
        key_name, ring = self.rings[rname]
        try:
            key = ring.build_key(key_name, p.get("group", ""), p.get("instances") or {})
        except ValueError as exc:
            if isinstance(exc, FragmentedKeysError):
                raise
            raise ShimError("unknown_ref", str(exc)) from exc
        self.keys[self._need(p, "ref")] = key
        return {}

    # metadata
    def op_meta_put(self, p: dict[str, Any]) -> Any:
        self._require_fk2("meta.put")
        ttl = p.get("ttl_s")
        digest = put_with_metadata(
            self._key(self._need(p, "key")),
            self._need(p, "value"),
            origin_request_id=self._need(p, "origin_request_id"),
            ttl=None if ttl is None else _ttl(ttl),
            handler=self.store(p),
        )
        return {"digest": digest}

    def op_meta_get(self, p: dict[str, Any]) -> Any:
        self._require_fk2("meta.get")
        keys = [self._key(r) for r in self._need(p, "keys")]
        out = []
        for entry in get_with_metadata(keys, handler=self.store(p)):
            meta = None
            if entry.meta is not None:
                meta = {
                    "stored_at": entry.meta.stored_at,
                    "origin_request_id": entry.meta.origin_request_id,
                    "ttl_s": entry.meta.ttl_s,
                }
            out.append({"value": entry.value, "meta": meta})
        return out


def _epoch_ms(moment: datetime) -> int:
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    delta = moment - datetime(1970, 1, 1, tzinfo=timezone.utc)
    return (delta.days * 86_400 + delta.seconds) * 1000 + delta.microseconds // 1000


def _parallel(workers: int, work: Callable[[], None]) -> None:
    errors: list[BaseException] = []

    def run() -> None:
        try:
            work()
        except BaseException as exc:  # noqa: BLE001
            errors.append(exc)

    threads = [threading.Thread(target=run) for _ in range(workers)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    if errors:
        raise errors[0]


def _error(exc: BaseException) -> dict[str, str]:
    if isinstance(exc, ShimError):
        return {"code": exc.code, "message": str(exc)}
    if isinstance(exc, FragmentedKeysError):
        return {"code": exc.code, "message": str(exc)}
    return {"code": "internal", "message": f"{type(exc).__name__}: {exc}"}


def serve(stdin: TextIO, stdout: TextIO) -> None:
    shim = Shim()
    for line in stdin:
        if not line.strip():
            continue
        try:
            req = json.loads(line)
            if not isinstance(req, dict):
                raise ShimError("bad_request", "request must be an object")
        except (ValueError, ShimError) as exc:
            resp: dict[str, Any] = {"id": None, "ok": False, "error": _error(exc if isinstance(exc, ShimError) else ShimError("bad_request", str(exc)))}
            stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
            stdout.flush()
            continue
        op = req.get("op", "")
        resp = {"id": req.get("id")}
        try:
            resp["ok"], resp["result"] = True, shim.handle(op, req)
        except Exception as exc:  # noqa: BLE001 - every failure becomes a protocol error
            resp = {"id": req.get("id"), "ok": False, "error": _error(exc)}
        stdout.write(json.dumps(resp, ensure_ascii=False) + "\n")
        stdout.flush()
        if op == "bye":
            return


def main() -> int:
    stdin = open(sys.stdin.fileno(), "r", encoding="utf-8", errors="surrogatepass", closefd=False)
    stdout = open(sys.stdout.fileno(), "w", encoding="utf-8", errors="surrogatepass", closefd=False)
    serve(stdin, stdout)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
