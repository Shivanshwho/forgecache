# ForgeCache — Engineering SLA Specification

**Component:** `forgecache` Build Runner & Shared Artifact Cache  
**Runtime Constraint:** Python 3.9+ standard library only for the core engine and remote CAS server.

## Core Build & Cache SLAs (Milestones 1–2)

| Check | Target SLA | Baseline (`v0.1.0`) |
| :--- | :--- | :--- |
| Phantom Cache Hits (`BUILD_MODE`, `src/core_schema.py -> release_bundle`) | `0` stale hits | Failing (`2`) |
| Relocated Workspace + Mtime Reuse | `100%` (`12/12`) | Failing (`0/12`) |
| Concurrent Cache Corruptions (8-thread read/write stress) | `0` errors | Failing (`450+`) |
| Early-Cutoff Rebuilt Targets (comment in `src/core_schema.py`) | `<= 2` rebuilt | Failing (`5/12`) |
| Early-Cutoff Duration | `< 0.55 s` | Passing (`~0.48 s`) |
| Cold Build Wall Time (DAG Scheduling) | `< 1.05 s` | Failing (`~1.32 s`) |
| Warm-Cache Verification Time | `< 0.25 s` | Passing (`~0.01 s`) |

## Storage & Eviction SLAs (Milestone 3)
1. **Bounded Disk Quota:** On-disk cache footprint stays `<= max_bytes` after every store.
2. **Hot-Entry Retention:** Repeatedly read entries are protected by LRU touch-on-hit and never evicted before colder entries.
3. **Safe Orphan GC:** Crashed `.tmp` files older than `max_age_s` are reclaimed without deleting fresh active `.tmp` writes.

## Distributed Cache & Reliability SLAs (Milestones 4–5)
1. **Gzipped Integrity:** Remote CAS payloads are transferred gzip-compressed and verified against `X-Content-SHA256` on both upload and download.
2. **Non-Blocking Failover:** Consecutive remote timeouts/5xx errors trip the circuit breaker so CI builds fall back to L1 local execution without stalling pipelines.
3. **Container & SLO Bounds:** Remote CAS container runs non-root under a `256 MB` memory limit with Prometheus `/metrics` and multi-window Grafana SLO alerts.
