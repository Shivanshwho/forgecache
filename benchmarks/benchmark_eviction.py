import json
import os
import shutil
import sys
import tempfile
import time

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from forgecache.cache_store import ArtifactCache


def run_eviction_benchmark() -> bool:
    tmp_dir = tempfile.mkdtemp(prefix="forgecache_evict_bench_")
    try:
        cache_dir = os.path.join(tmp_dir, "cache")
        max_bytes = 20_000
        cache = ArtifactCache(cache_dir, max_bytes=max_bytes, orphan_max_age_s=5.0)

        src = os.path.join(tmp_dir, "payload.json")
        with open(src, "w", encoding="utf-8") as f:
            json.dump({"blob": "x" * 3500}, f)

        # Seed 2 hot keys + 10 rotating cold keys
        cache.store("hot_a", src, "ha")
        cache.store("hot_b", src, "hb")
        dest = os.path.join(tmp_dir, "out.json")

        for i in range(10):
            time.sleep(0.01)
            cache.lookup("hot_a", dest)
            cache.lookup("hot_b", dest)
            time.sleep(0.01)
            cache.store(f"cold_{i:02d}", src, f"c{i}")

        # Simulate 3 crashed orphan .tmp files + 1 active .tmp file
        for j in range(3):
            p = os.path.join(cache_dir, f"orphan_{j}.json.dead.tmp")
            with open(p, "w", encoding="utf-8") as f:
                f.write("half")
            old = time.time() - 90.0
            os.utime(p, (old, old))
        active_tmp = os.path.join(cache_dir, "inflight.json.live.tmp")
        with open(active_tmp, "w", encoding="utf-8") as f:
            f.write("writing")

        gc_res = cache.gc(max_age_s=5.0)
        hot_ok = (
            cache.lookup("hot_a", dest) == "ha"
            and cache.lookup("hot_b", dest) == "hb"
        )
        quota_ok = cache.total_bytes() <= max_bytes
        orphan_ok = gc_res["orphans_removed"] == 3 and os.path.exists(active_tmp)

        print("\n=== ForgeCache LRU Eviction & Orphan GC Benchmark ===")
        print(f"[{'PASS' if quota_ok else 'FAIL'}] Quota <= {max_bytes} B -> {cache.total_bytes()} B (evictions={cache.stats.evictions})")
        print(f"[{'PASS' if hot_ok else 'FAIL'}] Hot keys retained   -> {hot_ok}")
        print(f"[{'PASS' if orphan_ok else 'FAIL'}] Orphan GC safety    -> removed={gc_res['orphans_removed']}, active_preserved={os.path.exists(active_tmp)}")
        return quota_ok and hot_ok and orphan_ok
    finally:
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    ok = run_eviction_benchmark()
    sys.exit(0 if ok else 1)
