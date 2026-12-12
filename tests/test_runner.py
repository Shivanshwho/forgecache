import json
import os
import shutil
import sys
import tempfile
import unittest

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from benchmarks.benchmark_suite import run_suite
from forgecache.cache_store import ArtifactCache
from forgecache.dag_runner import BuildRunner


class TestForgeCacheRunner(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="forgecache_unit_")
        src_fixture = os.path.join(REPO_ROOT, "fixtures", "monorepo_12")
        self.ws = os.path.join(self.tmp_dir, "ws")
        shutil.copytree(src_fixture, self.ws)
        self.cache = ArtifactCache(os.path.join(self.tmp_dir, "cache"))
        self.runner = BuildRunner(self.ws, self.cache, max_workers=4)

    def tearDown(self):
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def build(self, mode: str = "prod"):
        return self.runner.run_build(env={"BUILD_MODE": mode})

    def append_file(self, rel_path: str, text: str) -> None:
        with open(os.path.join(self.ws, rel_path), "a", encoding="utf-8") as f:
            f.write(text)

    def write_json(self, path: str, obj: dict) -> None:
        with open(path, "w", encoding="utf-8") as f:
            json.dump(obj, f)

    def test_basic_cold_build_succeeds(self):
        summary = self.build("staging")
        self.assertEqual(len(summary.results), 12)
        self.assertEqual(len(summary.rebuilt_targets), 12)
        with open(summary.results["release_bundle"].artifact_path, "r", encoding="utf-8") as f:
            artifact = json.load(f)
        self.assertEqual(artifact["env"]["BUILD_MODE"], "staging")

    def test_env_invalidation_and_early_cutoff(self):
        staging_hash = self.build("staging").results["release_bundle"].output_hash
        prod_hash = self.build("prod").results["release_bundle"].output_hash
        self.assertNotEqual(staging_hash, prod_hash)

        self.append_file("src/core_schema.py", "\n# non-semantic PR note\n")
        self.assertEqual(self.build("prod").rebuilt_targets, ["core_schema"])

    def test_corrupt_cache_checksum_rejected(self):
        self.write_json(self.cache._entry_path("k1"), {"payload": "{}", "sha256": "bad"})
        with self.assertRaises(ValueError):
            self.cache.lookup("k1", os.path.join(self.ws, "out.json"))

    def test_sla_benchmark_suite(self):
        m = run_suite()
        self.assertEqual(m.phantom_hits_count, 0)
        self.assertEqual(m.relocated_hits, m.total_targets)
        self.assertEqual(m.concurrent_corruption_errors, 0)
        self.assertLessEqual(m.comment_edit_rebuilt_count, 2)
        self.assertLess(m.comment_edit_duration_s, 0.55)
        self.assertLess(m.cold_duration_s, 1.05)
        self.assertLess(m.warm_duration_s, 0.25)


if __name__ == "__main__":
    unittest.main()
