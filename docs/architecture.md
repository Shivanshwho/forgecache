# ForgeCache Architecture & Design Trade-Offs

## 1. Action Keys & Early Cutoff (`forgecache/hasher.py`)
- **Trade-off:** Recursively hashing all raw transitive source files catches deep upstream edits but forces an `11/12` rebuild cascade on a single comment edit in `core_schema.py`.
- **Chosen design:** Key each target on relative source file SHA-256 digests, sorted declared `target.env_keys`, and compiled parent `output_hash` values (`dep_output_hashes`). Because `dag_runner` strips comment-only lines before hashing compiled outputs, comment edits stop after `1/12` rebuild while semantic edits propagate across all hops.

## 2. Lock-Free Atomic Cache Storage (`forgecache/cache_store.py`)
- **Trade-off:** Wrapping lookups and stores in `fcntl.flock` prevents partial reads but serializes concurrent readers behind slow writers and risks stale locks on crashed CI runners.
- **Chosen design:** Bundle metadata, SHA-256 checksum, and payload into one `{key}.json` document, stage to a unique `uuid4` `.tmp` file with `flush` + `os.fsync`, swap atomically via `os.replace`, and verify SHA-256 on read.

## 3. Dynamic DAG Ready-Queue (`forgecache/scheduler.py`)
- **Trade-off:** Static topological wave barriers stall fast branches (e.g., `core_schema` at `0.10 s`) behind slow unrelated roots (`legacy_assets` at `0.42 s`), and raising `max_workers` does not remove the barrier.
- **Chosen design:** One shared `ThreadPoolExecutor` driven by `wait(..., return_when=FIRST_COMPLETED)` and `unlock_dependents`, dispatching children the instant their own parents finish.

## 4. Bounded LRU Eviction & Orphan GC (`forgecache/eviction.py`)
- **Chosen design:** Track access recency via `os.utime` on cache hits and enforce `max_bytes` after atomic swap by evicting oldest entries first while preserving the newly stored entry and sweeping stale `.tmp` files past `max_age_s`.

## 5. Two-Tier Remote HTTP CAS & Circuit Breaker (`forgecache/remote_server.py`, `remote_client.py`)
- **Chosen design:** Ephemeral runners read/write L1 local disk first and transparently query/backfill an authenticated gzip HTTP CAS server protected by strict socket timeouts and a failure-threshold circuit breaker with half-open cooldown recovery.
