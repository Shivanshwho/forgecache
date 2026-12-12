import json
import os
import shutil
import sys
import tempfile
import time
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from forgecache.cache_store import ArtifactCache


class TestLRUEvictionAndOrphanGC(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="forgecache_evict_")
        self.cache_dir = os.path.join(self.tmp_dir, "cache")
        self.src_dir = os.path.join(self.tmp_dir, "src")
        self.out_dir = os.path.join(self.tmp_dir, "out")
        os.makedirs(self.src_dir, exist_ok=True)
        os.makedirs(self.out_dir, exist_ok=True)

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def _make_artifact(self, name: str, payload_size: int = 2048) -> str:
        p = os.path.join(self.src_dir, f"{name}.json")
        with open(p, "w", encoding="utf-8") as f:
            json.dump({"name": name, "blob": "a" * payload_size}, f)
        return p

    def test_lru_eviction_protects_hot_entries_under_quota(self):
        # Each bundle is ~2.2 KB; a 6 KB quota fits at most 2 entries cleanly.
        cache = ArtifactCache(self.cache_dir, max_bytes=6000)
        a1 = self._make_artifact("hot_key")
        a2 = self._make_artifact("cold_key")
        a3 = self._make_artifact("new_key")

        cache.store("hot_key", a1, "h1")
        time.sleep(0.02)
        cache.store("cold_key", a2, "h2")
        time.sleep(0.02)

        # Touch hot_key via lookup so cold_key becomes least recently used.
        hit = cache.lookup("hot_key", os.path.join(self.out_dir, "hot.json"))
        self.assertEqual(hit, "h1")
        time.sleep(0.02)

        # Storing a third entry must evict cold_key, keeping hot_key and new_key.
        cache.store("new_key", a3, "h3")
        self.assertLessEqual(cache.total_bytes(), 6000)
        self.assertIsNotNone(cache.lookup("hot_key", os.path.join(self.out_dir, "hot2.json")))
        self.assertIsNotNone(cache.lookup("new_key", os.path.join(self.out_dir, "new.json")))
        self.assertIsNone(cache.lookup("cold_key", os.path.join(self.out_dir, "cold.json")))
        self.assertGreaterEqual(cache.stats.evictions, 1)

    def test_orphan_gc_removes_stale_temps_only(self):
        cache = ArtifactCache(self.cache_dir, orphan_max_age_s=10.0)
        stale_tmp = os.path.join(self.cache_dir, "crashed_entry.json.1111.tmp")
        fresh_tmp = os.path.join(self.cache_dir, "active_entry.json.2222.tmp")
        with open(stale_tmp, "w", encoding="utf-8") as f:
            f.write("{partial")
        with open(fresh_tmp, "w", encoding="utf-8") as f:
            f.write("{in_flight")

        old_ts = time.time() - 120.0
        os.utime(stale_tmp, (old_ts, old_ts))

        report = cache.gc(max_age_s=10.0)
        self.assertEqual(report["orphans_removed"], 1)
        self.assertFalse(os.path.exists(stale_tmp))
        self.assertTrue(os.path.exists(fresh_tmp))


if __name__ == "__main__":
    unittest.main()
