# Changelog

## 2026-12-18

- `fk-shim`: `store.use` honours the optional `flush` flag (default true) so two shims can share one Redis db; verified Python and Go interoperate via `fk-tck interop`.
- Add the opt-in FK/2 profile (FK-SPEC 2.0): int64 versions, atomic `increment`/`reset_tag_version` with a public `ttl=` override and a 21-day / per-kind version TTL policy, canonical encoded composite string, implicit epoch tag, vtags, metadata sidecar, atomic memory and Redis handlers, and the `fk-shim` TCK conformance shim (FK/1 stays the default and unchanged) (`feature/fk2`).
