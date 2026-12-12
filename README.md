# ForgeCache — Hermetic Monorepo Build Runner & Distributed Artifact Cache

**ForgeCache** is a self-contained Python CI/CD build orchestration engine and two-tier content-addressable artifact cache (L1 local disk + L2 remote HTTP CAS) with Prometheus/Grafana SLO observability.

---

## Problem Statement

Engineering organizations running large multi-package monorepos across ephemeral CI runners routinely hit a progression of reliability and performance failures as build graphs grow:

1. **Silent Stale Builds & Broken Cross-Runner Reuse:** Naive build caches that key on absolute checkout paths, filesystem `mtime`, and shallow 1-hop dependencies break completely across ephemeral CI directories (`0%` relocated reuse), ignore build environment flags (`BUILD_MODE=staging` vs. `prod`), miss deep multi-hop upstream edits, and over-invalidate on harmless comment edits.
2. **Concurrent Cache Corruption:** Parallel CI workers writing split metadata and payload files directly onto live shared paths expose truncated or mismatched JSON artifacts to concurrent readers.
3. **Static Wave Scheduling Stalls:** Level-by-level topological execution forces fast DAG branches to sit idle behind unrelated slow targets in the same wave.
4. **Unbounded Disk Growth & Crash Leftovers:** Without a bounded eviction policy and orphan temp-file garbage collection, shared runner volumes hit `ENOSPC` or evict hot artifacts blindly.
5. **Ephemeral Runner Cold Starts & Blind Operations:** Local-only caches vanish when runners recycle, while remote caches without compression, integrity verification, circuit-breaking timeouts, and SLO telemetry turn transient network blips into pipeline outages.

**ForgeCache** solves these problems incrementally across five clean, verifiable engineering milestones—using **Python's standard library** for the entire core engine and remote CAS server so every invariant is transparent, inspectable, and zero-dependency.

---

## System Architecture

```mermaid
flowchart LR
    CLI["forgecache CLI / BuildRunner"] --> DAG["Dynamic DAG Scheduler\n(FIRST_COMPLETED Ready-Queue)"]
    DAG --> Hasher["Hermetic Action Hasher\n(Rel-Path SHA-256 + env_keys + dep_output_hashes)"]
    DAG --> L1["L1 Local Disk Cache\n(Atomic .tmp -> os.replace + LRU Quota + Orphan GC)"]
    L1 -- "Cache Miss / Backfill" --> CB["Circuit Breaker & Gzip Client"]
    CB -- "HTTP PUT/GET/HEAD + SHA-256" --> L2["L2 Remote HTTP CAS Server\n(/v1/artifacts, /health, /metrics)"]
    L2 --> Prom["Prometheus Scraper & Alert Rules"]
    Prom --> Graf["Grafana SLO Dashboard"]
```

---

## Engineering Implementation Plan (5 Milestones)

Every milestone is preserved as a clean Git branch and annotated tag so any stage of the platform can be inspected, benchmarked, or extended independently:

| Milestone | Branch / Tag | Engineering Focus & Key Deliverables | Verification Gate |
| :--- | :--- | :--- | :--- |
| **M1 — Brownfield Baseline** | `milestone/01-baseline`<br>`v0.1.0-baseline` | 12-target diamond monorepo fixture, baseline `hasher`, `cache_store`, `scheduler`, `dag_runner`, SLA spec (`docs/sla_spec.md`), and `cProfile` benchmark suite reproducing all 5 staging failures. | Smoke test passes; benchmark cleanly reproduces 5/7 SLA violations. |
| **M2 — Hermetic Cache & Dynamic DAG** | `milestone/02-hermetic-dag`<br>`v0.2.0-hermetic-dag` | Content-addressable relative hashing with `env_keys` + compiled `dep_output_hashes` early cutoff; lock-free atomic `.tmp` + `os.replace` + SHA-256 bundles; `FIRST_COMPLETED` dynamic ready-queue scheduler. | **7/7 Core SLAs PASS:** `0` stale hits, `100%` relocated reuse, `0` races, `<= 2` comment rebuilds (`< 0.55 s`), cold `< 1.05 s`, warm `< 0.25 s`. |
| **M3 — Bounded LRU Eviction & Orphan GC** | `milestone/03-lru-eviction`<br>`v0.3.0-lru-eviction` | Configurable `max_bytes` disk quota, touch-on-hit LRU eviction protecting hot entries, crash-safe orphan `.tmp` garbage collector (`max_age_s`), and live `CacheStats` telemetry. | Disk stays strictly `<= max_bytes`, hot entries retain `100%` hit rate, active `.tmp` writes are never evicted. |
| **M4 — Remote HTTP CAS, Bruno & JMeter** | `milestone/04-remote-http-cache`<br>`v0.4.0-remote-http-cache` | Threaded HTTP CAS server (`/health`, `/v1/artifacts/<key>`, `/metrics`) with Bearer auth, gzip compression, and SHA-256 verification; `TwoTierArtifactCache` with timeout circuit breaker; Bruno API suite (`ops/bruno/`) + JMeter load plan (`ops/jmeter/`). | L1→L2 backfill, gzip integrity, bad-checksum rejection, and circuit-breaker failover tests all pass. |
| **M5 — Docker & Grafana Observability** | `milestone/05-docker-observability`<br>`v0.5.0-docker-observability` | Multi-stage non-root `Dockerfile`, `docker-compose.yml` (`256 MB` memory cap + healthchecks), Prometheus scrape & multi-window SLO burn-rate alert rules, and auto-provisioned Grafana SLO dashboard. | Full test suite + benchmarks pass; container & Grafana configs validated. |

---

## Repository Structure

```text
forgecache/
├── README.md
├── LICENSE
├── pyproject.toml
├── Dockerfile
├── docker-compose.yml
├── docs/
│   ├── architecture.md
│   └── sla_spec.md
├── forgecache/
│   ├── __init__.py
│   ├── models.py
│   ├── hasher.py
│   ├── cache_store.py
│   ├── eviction.py
│   ├── scheduler.py
│   ├── dag_runner.py
│   ├── remote_server.py
│   ├── remote_client.py
│   └── cli.py
├── fixtures/
│   └── monorepo_12/
│       ├── build_manifest.json
│       └── src/*.py
├── benchmarks/
│   ├── benchmark_suite.py
│   └── benchmark_eviction.py
├── tests/
│   ├── test_runner.py
│   ├── test_eviction.py
│   └── test_remote_cache.py
└── ops/
    ├── bruno/forgecache_api/
    ├── jmeter/forgecache_load_test.jmx
    ├── prometheus/
    └── grafana/
```

---

## Quick Start

```bash
# Run the full unit test suite
python3 -m unittest discover -s tests -v

# Run the profiled core build & cache benchmark
python3 benchmarks/benchmark_suite.py --profile --json-out metrics.json

# Run the LRU disk-quota & orphan-GC benchmark (M3+)
python3 benchmarks/benchmark_eviction.py

# Start the local L2 Remote HTTP CAS server (M4+)
python3 -m forgecache.cli serve --port 8085 --cache-dir /tmp/forgecache_remote

# Start the full containerized server + Prometheus + Grafana stack (M5+)
docker compose up --build
```

### Checking Out Any Earlier Milestone
```bash
git checkout v0.1.0-baseline          # Reproduce the initial broken staging state
git checkout v0.2.0-hermetic-dag      # Core hermetic cache + dynamic DAG scheduler
git checkout v0.3.0-lru-eviction      # Bounded disk quota + orphan temp-file GC
git checkout v0.4.0-remote-http-cache # Remote HTTP CAS + circuit breaker + Bruno/JMeter
git checkout main                     # Full platform with Docker + Prometheus + Grafana
```
