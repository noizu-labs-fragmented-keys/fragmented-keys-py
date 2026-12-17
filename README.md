# fragmented-keys

Fragmented Key Management and Invalidation Library for use with Redis.

A Python port of [noizu-labs/fragmented-keys](https://github.com/noizu-labs/fragmented-keys) (PHP), adapted to use Redis as the cache backend.

## Overview

Fragmented Keys provide a straightforward way to manage and invalidate composite cache keys.

The library persists tag-instance versioning information in Redis (or another backend of your choice). When constructing composite/fragmented keys, these tags and their current versions are combined to generate the final cache key.

```
Cache Key = md5( base_key + tag1:version1 + tag2:version2 + ... )
```

Instead of deleting cached entries individually, you increment a tag's version — all keys that depend on that tag automatically resolve to a new cache key, leaving the old entries to expire naturally.

### How Invalidation Works

Say you have cached data tied to both a global greeting template and a per-user username. You can selectively invalidate only items linked to a specific user:

```python
user_tag = StandardTag("User.Username", user_id)
user_tag.increment()
```

Behind the scenes, only the targeted user's cached data is invalidated — everything else remains valid:

```mermaid
graph TD
    A[AllKeys] --> B["✅ Global.Greeting"]
    B --> C["✅ Other User Cached Greeting"]
    B --> D["❌ Targeted User"]

    style D fill:#f96,stroke:#c00,color:#000
    style B fill:#9f9,stroke:#090,color:#000
    style C fill:#9f9,stroke:#090,color:#000
```

Or you could invalidate *all* keys that depend on `Global.Greeting` — but make sure your database is ready for the traffic spike:

```python
greeting_tag = StandardTag("Global.Greeting", "global")
greeting_tag.increment()
```

```mermaid
graph TD
    A[AllKeys] --> B["❌ Global.Greeting"]
    B --> C["❌ Other User Cached Greeting"]
    B --> D["❌ Targeted User"]

    style B fill:#f96,stroke:#c00,color:#000
    style C fill:#f96,stroke:#c00,color:#000
    style D fill:#f96,stroke:#c00,color:#000
```

This tree-structured invalidation is the core power of fragmented keys: fine-grained control over which cached data expires, without needing to track individual cache entries.

## Installation

```bash
uv add fragmented-keys
```

Or with pip:

```bash
pip install fragmented-keys
```

## Quick Start

```python
from redis import Redis
from fragmented_keys import Configuration, RedisHandler, StandardTag, StandardKey

# Setup
client = Redis(host="127.0.0.1", port=6379)
Configuration.set_default_cache_handler(RedisHandler(client))
Configuration.set_global_prefix("MyApp")

# Create tags
user_tag = StandardTag("User", "42")
city_tag = StandardTag("City", "chicago")

# Build a composite key
key = StandardKey("UserDashboard", [user_tag, city_tag])
cache_key = key.get_key_str()  # MD5 hex digest

# Use it with Redis
data = client.get(cache_key)
if data is None:
    data = fetch_from_database()
    client.set(cache_key, data)

# Invalidate all keys depending on User:42
user_tag = StandardTag("User", "42")
user_tag.increment()
# Next call to get_key_str() with User:42 will produce a different key
```

## Tag Types

Tags represent a logical grouping that you would, under certain circumstances, want to invalidate associated cached data for. A `User:{id}` pair, a `Site:{siteId}`, etc. The library appends `@version` fields to tag-instance pairs so that when you want to invalidate a large swath of related items, you don't need to send dozens of delete requests to your cache — you make a single `tag.increment()` call and any keys using that tag-instance produce new cache keys automatically.

### StandardTag

Version is stored in the cache backend and can be incremented. Each increment changes the version by `+0.1`, invalidating all dependent keys.

```python
tag = StandardTag("User", "42")
tag.get_tag_version()   # Fetches or seeds version from cache
tag.increment()         # Version += 0.1, persisted to cache
tag.reset_tag_version() # Resets to a new time-based value
```

### ConstantTag

Version is fixed at construction time. Mutations are no-ops. Useful for incorporating non-versioned tag-instance details into large composite keys (e.g., an API version or schema version that rarely changes).

```python
tag = ConstantTag("ApiVersion", "v2", version=2.0)
tag.increment()         # No-op
tag.get_tag_version()   # Always 2.0
```

## Cache Handlers

### RedisHandler

Primary backend using `redis-py`. Supports `mget` for bulk version fetches and `setex` for TTL.

```python
from redis import Redis
from fragmented_keys import RedisHandler

handler = RedisHandler(Redis(host="127.0.0.1", port=6379))
```

### MemoryHandler

In-memory dict-based handler for testing.

```python
from fragmented_keys import MemoryHandler

handler = MemoryHandler()
```

### Custom Handlers

Implement the `CacheHandler` protocol:

```python
from fragmented_keys.protocols import CacheHandler

class MyHandler:
    def group_name(self) -> str:
        return "MyHandler"

    def get(self, key: str) -> str | None: ...
    def set(self, key: str, value: str, ttl: int | None = None) -> None: ...
    def get_multi(self, keys: list[str]) -> dict[str, str]: ...
```

## KeyRing

`FragmentedKeyRing` is a factory for defining reusable key templates and producing configured `StandardKey` instances.

```python
from redis import Redis
from fragmented_keys import FragmentedKeyRing, RedisHandler

redis_handler = RedisHandler(Redis())
memory_handler = MemoryHandler()

ring = FragmentedKeyRing(
    global_options={"type": "standard"},
    global_tag_options={
        "universe": {"type": "constant", "version": 1.0},
    },
    default_cache_handler="redis",
    cache_handlers={
        "redis": redis_handler,
        "memory": memory_handler,
    },
    default_prefix="MyApp",
)

# Define key templates
ring.define_key("Users", [
    "universe",
    {"tag": "planet", "cache_handler": "memory"},
    "city",
])

# Get a configured key object
key_obj = ring.get_key_obj("Users", ["MilkyWay", "Earth", "Chicago"])
cache_key = key_obj.get_key_str()

# Or use dynamic accessor
key_obj = ring.get_users_key_obj("MilkyWay", "Earth", "Chicago")
```

### Tag Options

Options are merged in order: global options → per-tag options → per-key overrides.

| Option | Type | Description |
|--------|------|-------------|
| `type` | `"standard"` \| `"constant"` | Tag type (default: `"standard"`) |
| `version` | `float` | Initial version value |
| `cache_handler` | `str` | Handler key from `cache_handlers` dict |
| `prefix` | `str` | Override global prefix for this tag |

## Configuration

Global defaults shared across all tags and keys:

```python
from fragmented_keys import Configuration

Configuration.set_default_cache_handler(handler)  # Fallback handler
Configuration.set_global_prefix("MyApp")           # Key namespace prefix
```

## FK/2 profile (FK-SPEC 2.0)

FK/1 (everything above) stays the default and its behaviour is frozen, so
existing caches and Django interop are unaffected. FK/2 is opt-in and derives
different keys (`fk2:` marker; a switch is one global cache miss, see spec 19).
It fixes FK/1's ambiguity: int64 versions seeded with `SET NX` and bumped by an
atomic `INCR`, canonical tag order, percent-encoded fields, an implicit epoch
tag, version-key TTLs, vtags, and an optional metadata sidecar.

Select it per key/tag/ring, or as the process default:

```python
from fragmented_keys import Configuration, FragmentedKeyRing, Profile, StandardKey, StandardTag, NO_TTL

Configuration.set_profile(Profile.FK2)        # process default ...
tag = StandardTag("user", "42", profile="fk2")                  # ... or per object
key = StandardKey("profile", [tag], profile="fk2")
ring = FragmentedKeyRing(profile=Profile.FK2)

key.get_key_str()          # md5 digest;  key.get_key_str(hash=False) -> "fk2:profile_:tepoch_global_:v1:tuser_42_:v..."
key.get_vtags()            # ["epoch:global@v1", "user:42@v302400000000"]
tag.increment()            # atomic, returns the new int version
tag.increment(ttl=60)      # public TTL override for this write (seconds), NO_TTL = never expire
tag.reset_tag_version(ttl=NO_TTL)
```

Configuration (all read at resolution/write time):

```python
Configuration.set_epoch(2)                                  # bust every key (default 1)
Configuration.set_version_ttl_default(21 * 24 * 3600)       # default 21 days, or NO_TTL
Configuration.set_version_ttl_kinds({"zebra": NO_TTL, "user.mustache": 1440})  # per tag name
Configuration.set_global_prefix("")                         # FK/2 default prefix is empty
Configuration.set_clock(lambda: now_ms)                     # injectable wall clock (ms)
```

Handlers need the FK/2 contract on top of `get`/`set`/`get_multi`: `set_nx`,
`incr(key, ttl)`, and `set_multi` for metadata. `MemoryHandler(clock=...)`
(locked, honours TTLs against the clock) and `RedisHandler` provide it.
`RedisHandler` uses `SET NX [PX]` for seeding, a one-key Lua script
(`INCR` + `PEXPIRE`/`PERSIST`, atomic and aborting on a non-integer so a corrupt
value never gets its TTL re-armed) for `incr`, and a `MULTI` of `SET`s for
`set_multi`. Rings: `ring.define_key(name, [...])` then
`ring.build_key(name, group_id, {"tag": "instance"})`. Metadata sidecar:
`put_with_metadata(key, value, origin_request_id=..., ttl=...)` and
`get_with_metadata([keys])`. Errors derive from `FragmentedKeysError`
(`ConflictError`, `InvalidInputError`, `BackendUnavailableError`,
`NotIntegerError`, `VersionOverflowError`).

### Conformance (TCK)

`python -m fragmented_keys.shim` (also the `fk-shim` script) is a test-only shim
speaking the `spec/tck/PROTOCOL.md` JSON-lines protocol (fk2 core/storage/metadata,
fk1 core; memory and redis stores). `FK_SPEC_DIR=<spec checkout> [FK_TEST_REDIS=host:port] ./run-tck.sh`
builds the runner and runs every case; `tests/test_tck.py` does the same under pytest.

## How It Works

1. Each `StandardTag` stores its current version in the cache backend under the key `{tag}_{instance}{prefix}`.
2. When building a composite key, `StandardKey` bulk-fetches all tag versions using `get_multi` (grouped by handler) for efficiency. `ConstantTag` instances are skipped in bulk fetches since their version is fixed.
3. The final key is `md5("{keyName}_{groupId}:t{tag1Name}:v{version1}:t{tag2Name}:v{version2}...")`.
4. Calling `tag.increment()` bumps the stored version by `0.1`, so subsequent key builds produce a different MD5 — effectively invalidating all cached data under the old key without deleting it.

## Development

```bash
# Install with dev dependencies
uv sync --extra dev

# Run tests (tests/test_redis_integration.py needs Redis on :6379;
# tests/test_fk2_redis.py uses FK_TEST_REDIS, default 127.0.0.1:6402, and skips without one)
uv run pytest tests/ -v
```

## License

MIT
