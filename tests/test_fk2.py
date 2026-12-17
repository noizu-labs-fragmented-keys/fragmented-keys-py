"""Unit tests for the FK/2 profile (FK-SPEC 2.0)."""

import json
import threading

import pytest

from fragmented_keys import (
    NO_TTL,
    ConflictError,
    Configuration,
    ConstantTag,
    FragmentedKeyRing,
    InvalidInputError,
    KeyRingError,
    MemoryHandler,
    NotIntegerError,
    Profile,
    StandardKey,
    StandardTag,
    VersionOverflowError,
    get_with_metadata,
    put_with_metadata,
)
from fragmented_keys import fk2

DEC_17 = 1797465600000  # 2026-12-17T00:00:00Z
SEED = 302400000000


class Clock:
    def __init__(self, ms: int = DEC_17) -> None:
        self.ms = ms

    def __call__(self) -> int:
        return self.ms


@pytest.fixture()
def clock():
    c = Clock()
    Configuration.set_clock(c)
    return c


@pytest.fixture()
def mem(clock):
    handler = MemoryHandler(clock=clock)
    Configuration.set_default_cache_handler(handler)
    Configuration.set_profile(Profile.FK2)
    return handler


def tag(name="user", instance="42", **kw):
    return StandardTag(name, instance, **kw)


class TestProfileSelection:
    def test_fk1_is_default_and_unchanged(self, memory_handler):
        key = StandardKey("k", [ConstantTag("a", "1", version=2.0)])
        assert key.profile is Profile.FK1
        assert key.get_key_str(hash=False) == "k_:ta_1Test:v2.0"

    def test_per_object_profile_overrides_process_default(self, mem):
        key = StandardKey("k", profile=Profile.FK1)
        assert key.profile is Profile.FK1
        assert StandardKey("k").profile is Profile.FK2

    def test_fk1_rejects_ttl_override(self, memory_handler):
        with pytest.raises(ValueError):
            StandardTag("a", "1").increment(ttl=10)

    def test_default_prefix_per_profile(self):
        assert Configuration.get_global_prefix(Profile.FK1) == "DefaultPrefix"
        assert Configuration.get_global_prefix(Profile.FK2) == ""
        assert Profile.coerce("FK/2") is Profile.FK2


class TestComposite:
    def test_appendix_c_example(self, mem):
        key = StandardKey("profile", [ConstantTag("env", "prod"), tag()])
        assert (
            key.get_key_str(hash=False)
            == "fk2:profile_:tenv_prod_:v1:tepoch_global_:v1:tuser_42_:v302400000000"
        )
        assert key.get_key_str() == "25538f7461ea5b51602de97ce5d219ca"

    def test_bare_key(self, mem):
        key = StandardKey("bare")
        assert key.get_key_str(hash=False) == "fk2:bare_:tepoch_global_:v1"
        assert key.get_key_str() == "560fbf7e3a936953720ed82f01edcac1"

    def test_encoding_is_single_pass_and_injective(self):
        assert fk2.encode("a_b:c%5F") == "a%5Fb%3Ac%255F"
        a = ConstantTag("a_b", "c", profile=Profile.FK2).get_tag_name()
        b = ConstantTag("a", "b_c", profile=Profile.FK2).get_tag_name()
        assert (a, b) == ("a%5Fb_c_", "a_b%5Fc_")

    def test_order_of_supply_is_irrelevant_and_duplicates_collapse(self, mem):
        a, b = ConstantTag("a", "1"), ConstantTag("b", "1")
        k1 = StandardKey("k", [a, b, a]).get_key_str()
        k2 = StandardKey("k", [b, a]).get_key_str()
        assert k1 == k2

    def test_conflict_on_differing_constant_versions(self, mem):
        key = StandardKey("k", [ConstantTag("a", "1", version=1), ConstantTag("a", "1", version=2)])
        with pytest.raises(ConflictError):
            key.get_key_str()

    def test_conflict_on_differing_kind(self, mem):
        key = StandardKey("k", [ConstantTag("a", "1"), StandardTag("a", "1")])
        with pytest.raises(ConflictError):
            key.get_key_str()

    def test_epoch_and_prefix_read_at_resolution_time(self, mem):
        key = StandardKey("k")
        before = key.get_key_str(hash=False)
        Configuration.set_epoch(2)
        Configuration.set_global_prefix("P")
        after = key.get_key_str(hash=False)
        assert before == "fk2:k_:tepoch_global_:v1"
        assert after == "fk2:k_:tepoch_global_P:v2"

    def test_explicit_epoch_tag_replaces_implicit(self, mem):
        pinned = ConstantTag("epoch", "global", version=7)
        assert StandardKey("k", [pinned]).get_key_str(hash=False) == "fk2:k_:tepoch_global_:v7"

    def test_invalid_input(self, mem):
        with pytest.raises(InvalidInputError):
            ConstantTag("", "x")
        with pytest.raises(InvalidInputError):
            ConstantTag("a", "x", version=1.5)
        with pytest.raises(InvalidInputError):
            StandardKey("").get_key_str()
        with pytest.raises(InvalidInputError):
            StandardKey("k\ud800").get_key_str()

    def test_vtags_and_surrogate_keys(self, mem):
        key = StandardKey("k", [tag(), ConstantTag("env", "prod", prefix="P")])
        assert key.get_vtags() == ["env:prod@v1", "epoch:global@v1", f"user:42@v{SEED}"]
        assert key.get_surrogate_keys() == ["env:prod", "epoch:global", "user:42"]


class TestVersions:
    def test_seed_math(self, mem):
        assert fk2.seed_for(DEC_17) == SEED
        assert fk2.seed_for(fk2.FK_EPOCH_MS - 1) == -10

    def test_seed_stored_and_stable(self, mem, clock):
        t = tag()
        assert t.get_tag_version() == SEED
        clock.ms += 5000
        assert t.get_tag_version() == SEED
        assert mem.get("fk2:v:user_42_") == str(SEED)

    def test_increment_returns_new_version_and_changes_key(self, mem):
        t, key = tag(), None
        key = StandardKey("k", [t])
        before = key.get_key_str()
        assert t.increment() == SEED + 1
        assert key.get_key_str() != before

    def test_increment_never_starts_from_one(self, mem):
        assert tag("fresh", "1").increment() == SEED + 1

    def test_reset_never_lowers(self, mem, clock):
        t = tag()
        t.increment()
        clock.ms += 10  # new seed = SEED + 100
        assert t.reset_tag_version() == SEED + 100
        clock.ms -= 10_000_000  # clock far behind: seed < current
        assert t.reset_tag_version() == SEED + 101

    def test_overflow_fails_closed(self, mem):
        mem.set("fk2:v:user_42_", str(fk2.INT64_MAX))
        with pytest.raises(VersionOverflowError):
            tag().increment()
        assert mem.get("fk2:v:user_42_") == str(fk2.INT64_MAX)

    def test_legacy_float_is_overwritten_not_reinterpreted(self, mem):
        for legacy in ("1748000000000.2002", "007", "", "9223372036854775808"):
            mem.set("fk2:v:user_42_", legacy)
            assert tag().get_tag_version() == SEED
        mem.set("fk2:v:user_42_", "1748000000000.0")
        assert tag().increment() == SEED + 1

    def test_concurrent_increments_are_atomic(self, mem):
        t = tag()
        t.get_tag_version()

        def work():
            for _ in range(100):
                t.increment()

        threads = [threading.Thread(target=work) for _ in range(8)]
        [x.start() for x in threads]
        [x.join() for x in threads]
        assert t.get_tag_version() == SEED + 800

    def test_bulk_fetch_is_one_get_multi_per_handler(self, mem):
        calls = []
        real = mem.get_multi
        mem.get_multi = lambda keys: calls.append(list(keys)) or real(keys)
        tags = [tag("a", "1"), tag("b", "2"), ConstantTag("c", "3")]
        StandardKey("k", tags).get_key_str()
        StandardKey("k", tags).get_key_str()
        assert len(calls) == 2
        assert calls[0] == ["fk2:v:a_1_", "fk2:v:b_2_"]


class TestTtlPolicy:
    def test_default_is_21_days_and_applied_on_seed(self, mem):
        tag().get_tag_version()
        assert mem.pttl("fk2:v:user_42_") == 1814400 * 1000

    def test_per_kind_table_and_none(self, mem):
        Configuration.set_version_ttl_kinds({"zebra": NO_TTL, "user.mustache": 1440})
        for name in ("zebra", "user.mustache", "user"):
            tag(name, "1").get_tag_version()
        assert mem.pttl("fk2:v:zebra_1_") is None
        assert mem.pttl("fk2:v:user.mustache_1_") == 1440 * 1000
        assert mem.pttl("fk2:v:user_1_") == 1814400 * 1000

    def test_reads_do_not_extend_and_increment_refreshes(self, mem, clock):
        Configuration.set_version_ttl_kinds({"user": 600})
        t = tag()
        t.get_tag_version()
        clock.ms += 100_000
        t.get_tag_version()
        assert mem.pttl("fk2:v:user_42_") == 500_000
        t.increment()
        assert mem.pttl("fk2:v:user_42_") == 600_000

    def test_public_ttl_override_on_increment_and_reset(self, mem, clock):
        t = tag()
        t.increment(ttl=30)
        assert mem.pttl("fk2:v:user_42_") == 30_000
        t.increment(ttl=NO_TTL)
        assert mem.pttl("fk2:v:user_42_") is None
        clock.ms += 10
        t.reset_tag_version(ttl=45)
        assert mem.pttl("fk2:v:user_42_") == 45_000
        with pytest.raises(InvalidInputError):
            t.increment(ttl=-1)

    def test_expiry_reseeds_to_a_larger_version(self, mem, clock):
        Configuration.set_version_ttl_kinds({"user": 10})
        t = tag()
        t.get_tag_version()
        clock.ms += 11_000
        assert t.get_tag_version() > SEED


class TestHandlerContract:
    def test_set_nx_and_incr(self, mem):
        assert mem.set_nx("k", "1") is True
        assert mem.set_nx("k", "2") is False
        assert mem.incr("k") == 2
        assert mem.incr("missing") == 1

    def test_incr_rejects_non_canonical(self, mem):
        for bad in ("1.5", "007", "", "x", "9223372036854775808", "+1"):
            mem.set("k", bad)
            with pytest.raises(NotIntegerError):
                mem.incr("k")
            assert mem.get("k") == bad

    def test_incr_ttl_argument(self, mem, clock):
        mem.set("k", "1", 100)
        mem.incr("k")
        assert mem.pttl("k") == 100_000  # unchanged
        mem.incr("k", 5)
        assert mem.pttl("k") == 5_000
        mem.incr("k", NO_TTL)
        assert mem.pttl("k") is None

    def test_set_replaces_ttl(self, mem):
        mem.set("k", "v", 10)
        mem.set("k", "v")
        assert mem.pttl("k") is None


class TestRings:
    def test_build_key_resolves_instances(self, mem):
        ring = FragmentedKeyRing(default_cache_handler="memory", cache_handlers={"memory": mem})
        ring.define_key(
            "profile",
            [
                "user",
                {"tag": "env", "type": "constant", "instance": "prod"},
                {"tag": "flag", "type": "constant"},
            ],
        )
        key = ring.build_key("profile", instances={"user": "42"})
        assert key.get_key_str(hash=False) == (
            f"fk2:profile_:tenv_prod_:v1:tepoch_global_:v1:tflag__:v1:tuser_42_:v{SEED}"
        )
        with pytest.raises(KeyRingError):
            ring.build_key("profile")

    def test_ring_prefix_applies_to_tags_and_epoch(self, mem):
        ring = FragmentedKeyRing(
            default_cache_handler="memory", cache_handlers={"memory": mem}, default_prefix="R"
        )
        ring.define_key("k", [{"tag": "c", "type": "constant", "instance": "x", "prefix": "own"}])
        raw = ring.build_key("k").get_key_str(hash=False)
        assert raw == "fk2:k_:tc_x_own:v1:tepoch_global_R:v1"

    def test_duplicate_tag_names_rejected(self, mem):
        ring = FragmentedKeyRing(cache_handlers={"memory": mem}, default_cache_handler="memory")
        with pytest.raises(InvalidInputError):
            ring.define_key("k", ["a", "a"])

    def test_ring_fk1_default_prefix_unchanged(self):
        assert FragmentedKeyRing()._default_prefix == "DefaultPrefix"


class TestMetadata:
    def test_roundtrip_and_sidecar_bytes(self, mem, clock):
        key = StandardKey("k", [ConstantTag("a", "1")])
        digest = put_with_metadata(key, "payload", origin_request_id='r"1\n', ttl=60)
        assert mem.get(digest) == "payload"
        assert mem.get(digest + ":meta") == (
            '{"stored_at":"2026-12-17T00:00:00Z","origin_request_id":"r\\"1\\u000a","ttl_s":60}'
        )
        assert mem.pttl(digest) == mem.pttl(digest + ":meta") == 60_000
        entry = get_with_metadata([key])[0]
        assert entry.value == "payload"
        assert entry.meta.origin_request_id == 'r"1\n'
        assert json.loads(mem.get(digest + ":meta"))["ttl_s"] == 60

    def test_tolerates_missing_and_broken_sidecars(self, mem):
        key = StandardKey("k")
        digest = key.get_key_str()
        mem.set(digest, "v")
        assert get_with_metadata([key])[0].meta is None
        mem.set(digest + ":meta", "not json")
        assert get_with_metadata([key])[0].meta is None
        mem.set(digest + ":meta", '{"stored_at":"x"}')
        assert get_with_metadata([key])[0].meta is None
        mem.set(digest + ":meta", '{"stored_at":"x","origin_request_id":"y","ttl_s":null,"more":1}')
        assert get_with_metadata([key])[0].meta.ttl_s is None
        mem.set(digest, "v")
        mem._cache.pop(digest)
        assert get_with_metadata([key])[0].value is None
