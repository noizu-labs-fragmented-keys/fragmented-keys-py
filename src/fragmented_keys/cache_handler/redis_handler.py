from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from fragmented_keys.errors import NotIntegerError
from fragmented_keys.ttl import NoTtl

if TYPE_CHECKING:
    from redis import Redis

# Atomic increment + TTL change in one server-side step. A plain MULTI of
# INCR + PEXPIRE would still run PEXPIRE when INCR fails (EXEC does not abort
# on a command error), re-arming the TTL of a corrupt value; a script aborts
# at the failing INCR and applies nothing. The value is returned as a string
# (GET) because Lua numbers are doubles and would corrupt values above 2^53.
_INCR_SCRIPT = """
redis.call('INCR', KEYS[1])
if ARGV[1] == 'persist' then
  redis.call('PERSIST', KEYS[1])
elseif ARGV[1] ~= 'keep' then
  redis.call('PEXPIRE', KEYS[1], ARGV[1])
end
return redis.call('GET', KEYS[1])
"""


def _decode(val: str | bytes) -> str:
    return val if isinstance(val, str) else val.decode("utf-8")


class RedisHandler:
    """Redis cache handler.

    FK/2 operations use single atomic Redis commands: ``set_nx`` is
    ``SET key value NX [PX ms]``, ``incr`` is a one-key Lua script
    (``INCR`` + ``PEXPIRE``/``PERSIST``), ``set_multi`` is a ``MULTI`` of ``SET``.
    """

    def __init__(self, client: Redis) -> None:
        self._client = client
        self._incr = client.register_script(_INCR_SCRIPT)

    @property
    def unavailable_errors(self) -> tuple[type[BaseException], ...]:
        """Exceptions that mean "backend unreachable" (mapped to backend_unavailable)."""
        from redis.exceptions import ConnectionError as RedisConnectionError
        from redis.exceptions import TimeoutError as RedisTimeoutError

        return (RedisConnectionError, RedisTimeoutError, OSError)

    def group_name(self) -> str:
        return "RedisHandler"

    def get(self, key: str) -> str | None:
        val = self._client.get(key)
        if val is None:
            return None
        return _decode(val)

    def set(self, key: str, value: str, ttl: int | NoTtl | None = None) -> None:
        if ttl is None or isinstance(ttl, NoTtl):
            self._client.set(key, value)
        else:
            self._client.setex(key, ttl, value)

    def get_multi(self, keys: list[str]) -> dict[str, str]:
        if not keys:
            return {}
        values = self._client.mget(keys)
        result: dict[str, str] = {}
        for k, v in zip(keys, values):
            if v is not None:
                result[k] = _decode(v)
        return result

    # -- FK/2 contract -----------------------------------------------------------

    def set_nx(self, key: str, value: str, ttl: int | NoTtl | None = None) -> bool:
        if ttl is None or isinstance(ttl, NoTtl):
            return bool(self._client.set(key, value, nx=True))
        return bool(self._client.set(key, value, nx=True, px=int(ttl) * 1000))

    def incr(self, key: str, ttl: int | NoTtl | None = None) -> int:
        from redis.exceptions import ResponseError

        if ttl is None:
            mode = "keep"
        elif isinstance(ttl, NoTtl):
            mode = "persist"
        else:
            mode = str(int(ttl) * 1000)
        try:
            return int(_decode(self._incr(keys=[key], args=[mode])))
        except ResponseError as exc:
            text = str(exc).lower()
            if "not an integer" in text or "overflow" in text or "wrongtype" in text:
                raise NotIntegerError(str(exc)) from exc
            raise

    def set_multi(self, entries: Iterable[tuple[str, str, int | NoTtl | None]]) -> None:
        pipe = self._client.pipeline(transaction=True)
        for key, value, ttl in entries:
            if ttl is None or isinstance(ttl, NoTtl):
                pipe.set(key, value)
            else:
                pipe.set(key, value, px=int(ttl) * 1000)
        pipe.execute()

    def pttl(self, key: str) -> int | None:
        """Remaining TTL in ms (``PTTL``), or ``None`` if absent or without expiry."""
        remaining = int(self._client.pttl(key))
        return None if remaining < 0 else remaining
