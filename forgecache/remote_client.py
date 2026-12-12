import gzip
import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.request
from typing import Optional
from uuid import uuid4

from forgecache.cache_store import ArtifactCache


class CircuitBreaker:
    """Protects CI builds from hanging when the remote HTTP CAS is unreachable."""

    def __init__(self, failure_threshold: int = 3, recovery_timeout_s: float = 15.0):
        self.failure_threshold = failure_threshold
        self.recovery_timeout_s = recovery_timeout_s
        self._lock = threading.Lock()
        self.consecutive_failures = 0
        self.opened_at: Optional[float] = None
        self.trips = 0

    def allow_request(self) -> bool:
        with self._lock:
            if self.opened_at is None:
                return True
            if (time.monotonic() - self.opened_at) >= self.recovery_timeout_s:
                return True
            return False

    def record_success(self) -> None:
        with self._lock:
            self.consecutive_failures = 0
            self.opened_at = None

    def record_failure(self) -> None:
        with self._lock:
            self.consecutive_failures += 1
            if self.consecutive_failures >= self.failure_threshold and self.opened_at is None:
                self.opened_at = time.monotonic()
                self.trips += 1

    @property
    def is_open(self) -> bool:
        with self._lock:
            return self.opened_at is not None


class RemoteCacheClient:
    """HTTP CAS client supporting gzip transfer, SHA-256 verification, and circuit breaking."""

    def __init__(
        self,
        base_url: str,
        auth_token: Optional[str] = None,
        timeout_s: float = 2.0,
        circuit_breaker: Optional[CircuitBreaker] = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.auth_token = auth_token
        self.timeout_s = timeout_s
        self.breaker = circuit_breaker or CircuitBreaker()

    def _headers(self) -> dict:
        hdrs = {"Accept-Encoding": "gzip"}
        if self.auth_token:
            hdrs["Authorization"] = f"Bearer {self.auth_token}"
        return hdrs

    def get_bundle(self, key: str) -> Optional[dict]:
        if not self.breaker.allow_request():
            return None
        url = f"{self.base_url}/v1/artifacts/{key}"
        req = urllib.request.Request(url, headers=self._headers(), method="GET")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                raw = resp.read()
                if resp.headers.get("Content-Encoding", "").lower() == "gzip":
                    raw = gzip.decompress(raw)
                bundle = json.loads(raw.decode("utf-8"))
                actual_sha = hashlib.sha256(bundle["payload"].encode("utf-8")).hexdigest()
                if actual_sha != bundle["sha256"]:
                    raise ValueError(f"Remote checksum mismatch for key {key}")
                self.breaker.record_success()
                return bundle
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                self.breaker.record_success()
                return None
            self.breaker.record_failure()
            return None
        except Exception:
            self.breaker.record_failure()
            return None

    def put_bundle(self, key: str, bundle: dict) -> bool:
        if not self.breaker.allow_request():
            return False
        url = f"{self.base_url}/v1/artifacts/{key}"
        raw = gzip.compress(json.dumps(bundle).encode("utf-8"), compresslevel=6)
        hdrs = self._headers()
        hdrs.update(
            {
                "Content-Type": "application/json",
                "Content-Encoding": "gzip",
                "X-Content-SHA256": str(bundle["sha256"]),
            }
        )
        req = urllib.request.Request(url, data=raw, headers=hdrs, method="PUT")
        try:
            with urllib.request.urlopen(req, timeout=self.timeout_s) as resp:
                ok = resp.status in (200, 201)
                if ok:
                    self.breaker.record_success()
                else:
                    self.breaker.record_failure()
                return ok
        except Exception:
            self.breaker.record_failure()
            return False


class TwoTierArtifactCache:
    """L1 local filesystem cache backed by an L2 remote HTTP CAS tier."""

    def __init__(self, local_cache: ArtifactCache, remote_client: RemoteCacheClient):
        self.local = local_cache
        self.remote = remote_client
        self.remote_hits = 0

    def lookup(self, key: str, dest_file: str) -> Optional[str]:
        hit = self.local.lookup(key, dest_file)
        if hit is not None:
            return hit

        bundle = self.remote.get_bundle(key)
        if bundle is None:
            return None

        self.local._restore_file(dest_file, bundle["payload"])
        # Backfill L1 local disk cache cleanly for subsequent warm runs.
        tmp_src = os.path.join(self.local.cache_dir, f"backfill_{uuid4()}.json.tmp")
        try:
            with open(tmp_src, "w", encoding="utf-8") as f:
                f.write(bundle["payload"])
            self.local.store(key, tmp_src, str(bundle["output_hash"]))
        finally:
            if os.path.exists(tmp_src):
                os.remove(tmp_src)

        self.remote_hits += 1
        return str(bundle["output_hash"])

    def store(self, key: str, src_file: str, output_hash: str, slow_flush: bool = False) -> None:
        self.local.store(key, src_file, output_hash, slow_flush=slow_flush)
        bundle = self.local._read_json(self.local._entry_path(key))
        if bundle is not None:
            self.remote.put_bundle(key, bundle)
