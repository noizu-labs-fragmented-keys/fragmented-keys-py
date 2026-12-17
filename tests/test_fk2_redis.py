"""FK/2 handler contract against a real Redis (skipped when none is reachable).

Set ``FK_TEST_REDIS`` to ``host:port`` (default ``127.0.0.1:6402``); uses db 14.
"""

import os

import pytest
from redis import Redis

from fragmented_keys import (
    NO_TTL,
    Configuration,
    NotIntegerError,
    Profile,
    RedisHandler,
    StandardKey,
    StandardTag,
    VersionOverflowError,
)


@pytest.fixture()
def handler():
    host, _, port = os.environ.get("FK_TEST_REDIS", "127.0.0.1:6402").rpartition(":")
    client = Redis(host=host, port=int(port), db=14, socket_connect_timeout=0.5, decode_responses=True)
    try:
        client.ping()
    except Exception:
        pytest.skip("no redis available for the FK/2 handler tests")
    client.flushdb()
    h = RedisHandler(client)
    Configuration.set_default_cache_handler(h)
    Configuration.set_profile(Profile.FK2)
    yield h
    client.flushdb()


def test_set_nx_is_atomic_and_carries_ttl(handler):
    assert handler.set_nx("k", "1", 100) is True
    assert handler.set_nx("k", "2", 100) is False
    assert handler.get("k") == "1"
    assert 0 < handler.pttl("k") <= 100_000


def test_incr_ttl_modes(handler):
    handler.set("k", "5", 100)
    assert handler.incr("k") == 6
    assert 0 < handler.pttl("k") <= 100_000  # kept
    assert handler.incr("k", 10) == 7
    assert 0 < handler.pttl("k") <= 10_000
    assert handler.incr("k", NO_TTL) == 8
    assert handler.pttl("k") is None
    assert handler.incr("missing") == 1


def test_incr_errors_change_nothing(handler):
    handler.set("k", "1.5", 100)
    with pytest.raises(NotIntegerError):
        handler.incr("k", 5)
    assert handler.get("k") == "1.5"
    assert handler.pttl("k") > 10_000  # TTL was not re-armed
    handler.set("max", str(2**63 - 1))
    with pytest.raises(NotIntegerError):
        handler.incr("max")


def test_large_versions_survive_the_script(handler):
    handler.set("k", str(2**63 - 2))
    assert handler.incr("k") == 2**63 - 1


def test_set_multi_shares_ttl(handler):
    handler.set_multi([("a", "1", 50), ("b", "2", 50), ("c", "3", None)])
    assert handler.get_multi(["a", "b", "c", "d"]) == {"a": "1", "b": "2", "c": "3"}
    assert 0 < handler.pttl("a") <= 50_000
    assert handler.pttl("c") is None


def test_tag_increment_and_overflow(handler):
    tag = StandardTag("user", "42")
    first = tag.get_tag_version()
    assert tag.increment() == first + 1
    assert tag.increment(ttl=30) == first + 2
    assert 0 < handler.pttl("fk2:v:user_42_") <= 30_000
    handler.set("fk2:v:user_42_", str(2**63 - 1))
    with pytest.raises(VersionOverflowError):
        tag.increment()


def test_key_roundtrip(handler):
    tag = StandardTag("user", "42")
    key = StandardKey("k", [tag])
    before = key.get_key_str()
    tag.increment()
    assert key.get_key_str() != before
