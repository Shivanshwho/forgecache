import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from forgecache.cache_store import ArtifactCache
from forgecache.dag_runner import BuildRunner
from forgecache.remote_client import CircuitBreaker, RemoteCacheClient, TwoTierArtifactCache
from forgecache.remote_server import create_cas_server


class TestRemoteHTTPCache(unittest.TestCase):
    def setUp(self):
        self.tmp_dir = tempfile.mkdtemp(prefix="forgecache_remote_")
        self.server_cache = os.path.join(self.tmp_dir, "remote_store")
        self.token = "forge-ci-token"
        self.server = create_cas_server(
            "127.0.0.1", 0, self.server_cache, auth_token=self.token
        )
        self.port = self.server.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}"
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        shutil.rmtree(self.tmp_dir, ignore_errors=True)

    def test_cross_runner_two_tier_sharing_and_metrics(self):
        fixture = os.path.join(REPO_ROOT, "fixtures", "monorepo_12")
        ws_a = os.path.join(self.tmp_dir, "runner_a")
        ws_b = os.path.join(self.tmp_dir, "runner_b")
        shutil.copytree(fixture, ws_a)
        shutil.copytree(fixture, ws_b)

        client_a = RemoteCacheClient(self.base_url, auth_token=self.token)
        cache_a = TwoTierArtifactCache(ArtifactCache(os.path.join(self.tmp_dir, "l1_a")), client_a)
        runner_a = BuildRunner(ws_a, cache_a, max_workers=4)
        cold = runner_a.run_build(env={"BUILD_MODE": "prod"})
        self.assertEqual(len(cold.rebuilt_targets), 12)

        # Ephemeral runner B starts with an empty L1 cache and gets 12/12 hits from L2 remote CAS.
        client_b = RemoteCacheClient(self.base_url, auth_token=self.token)
        cache_b = TwoTierArtifactCache(ArtifactCache(os.path.join(self.tmp_dir, "l1_b")), client_b)
        runner_b = BuildRunner(ws_b, cache_b, max_workers=4)
        remote_warm = runner_b.run_build(env={"BUILD_MODE": "prod"})
        self.assertEqual(len(remote_warm.cached_targets), 12)
        self.assertEqual(cache_b.remote_hits, 12)

        # Verify Prometheus /metrics exposition format reports hits and stores.
        with urllib.request.urlopen(f"{self.base_url}/metrics") as resp:
            text = resp.read().decode("utf-8")
        self.assertIn("forgecache_cache_hits_total 12", text)
        self.assertIn("forgecache_stores_total 12", text)

    def test_bad_checksum_rejected_and_auth_enforced(self):
        bad_payload = json.dumps({"payload": '{"ok":1}', "output_hash": "h1", "sha256": "deadbeef"}).encode("utf-8")
        req_unauth = urllib.request.Request(f"{self.base_url}/v1/artifacts/badkey", data=bad_payload, method="PUT")
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req_unauth)
        self.assertEqual(ctx.exception.code, 401)

        req_bad = urllib.request.Request(
            f"{self.base_url}/v1/artifacts/badkey",
            data=bad_payload,
            headers={"Authorization": f"Bearer {self.token}", "X-Content-SHA256": "deadbeef"},
            method="PUT",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx2:
            urllib.request.urlopen(req_bad)
        self.assertEqual(ctx2.exception.code, 400)

    def test_circuit_breaker_degrades_gracefully_on_unreachable_remote(self):
        breaker = CircuitBreaker(failure_threshold=2, recovery_timeout_s=30.0)
        dead_client = RemoteCacheClient("http://127.0.0.1:1", timeout_s=0.2, circuit_breaker=breaker)
        self.assertIsNone(dead_client.get_bundle("k1"))
        self.assertIsNone(dead_client.get_bundle("k2"))
        self.assertTrue(breaker.is_open)
        self.assertEqual(breaker.trips, 1)
        # Subsequent lookups short-circuit immediately without blocking.
        self.assertFalse(breaker.allow_request())


if __name__ == "__main__":
    unittest.main()
