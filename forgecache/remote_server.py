import gzip
import hashlib
import json
import os
import re
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Dict, Optional
from uuid import uuid4

from forgecache import __version__
from forgecache.cache_store import ArtifactCache

KEY_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")


class ServerMetrics:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.requests_total: Dict[str, int] = {}
        self.checksum_errors: int = 0
        self.duration_sum_s: float = 0.0
        self.duration_count: int = 0

    def record(self, route: str, status: int, elapsed_s: float) -> None:
        label = f'{route}:{status}'
        with self._lock:
            self.requests_total[label] = self.requests_total.get(label, 0) + 1
            self.duration_sum_s += elapsed_s
            self.duration_count += 1

    def record_checksum_error(self) -> None:
        with self._lock:
            self.checksum_errors += 1

    def render_prometheus(self, cache: ArtifactCache) -> str:
        lines = [
            "# HELP forgecache_cache_hits_total Total L2 artifact cache hits",
            "# TYPE forgecache_cache_hits_total counter",
            f"forgecache_cache_hits_total {cache.stats.hits}",
            "# HELP forgecache_cache_misses_total Total L2 artifact cache misses",
            "# TYPE forgecache_cache_misses_total counter",
            f"forgecache_cache_misses_total {cache.stats.misses}",
            "# HELP forgecache_stores_total Total L2 artifact stores",
            "# TYPE forgecache_stores_total counter",
            f"forgecache_stores_total {cache.stats.stores}",
            "# HELP forgecache_evictions_total Total LRU evictions",
            "# TYPE forgecache_evictions_total counter",
            f"forgecache_evictions_total {cache.stats.evictions}",
            "# HELP forgecache_bytes_stored Current bytes stored in L2 cache",
            "# TYPE forgecache_bytes_stored gauge",
            f"forgecache_bytes_stored {cache.total_bytes()}",
            "# HELP forgecache_checksum_errors_total Rejected payloads with invalid SHA-256",
            "# TYPE forgecache_checksum_errors_total counter",
            f"forgecache_checksum_errors_total {self.checksum_errors}",
            "# HELP forgecache_request_duration_seconds_sum Cumulative HTTP request duration",
            "# TYPE forgecache_request_duration_seconds_sum counter",
            f"forgecache_request_duration_seconds_sum {self.duration_sum_s:.6f}",
            "# HELP forgecache_request_duration_seconds_count Total HTTP requests observed",
            "# TYPE forgecache_request_duration_seconds_count counter",
            f"forgecache_request_duration_seconds_count {self.duration_count}",
        ]
        with self._lock:
            lines.append("# HELP forgecache_http_requests_total HTTP requests by route and status")
            lines.append("# TYPE forgecache_http_requests_total counter")
            for k, count in sorted(self.requests_total.items()):
                route, status = k.rsplit(":", 1)
                lines.append(
                    f'forgecache_http_requests_total{{route="{route}",status="{status}"}} {count}'
                )
        return "\n".join(lines) + "\n"


def make_cas_handler(
    cache: ArtifactCache,
    metrics: ServerMetrics,
    auth_token: Optional[str] = None,
):
    class RemoteCASHandler(BaseHTTPRequestHandler):
        def log_message(self, fmt: str, *args) -> None:
            pass

        def _send_bytes(
            self,
            status: int,
            data: bytes,
            content_type: str = "application/json",
            extra_headers: Optional[Dict[str, str]] = None,
            head_only: bool = False,
        ) -> None:
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            if extra_headers:
                for k, v in extra_headers.items():
                    self.send_header(k, v)
            self.end_headers()
            if not head_only:
                self.wfile.write(data)

        def _send_json(self, status: int, body: dict) -> None:
            self._send_bytes(status, json.dumps(body).encode("utf-8"))

        def _authorized(self) -> bool:
            if not auth_token:
                return True
            if self.headers.get("Authorization", "") != f"Bearer {auth_token}":
                self._send_json(401, {"error": "unauthorized"})
                return False
            return True

        def _extract_key(self) -> Optional[str]:
            path = self.path.split("?", 1)[0]
            prefix = "/v1/artifacts/"
            if not path.startswith(prefix):
                return None
            key = path[len(prefix):]
            if not KEY_RE.match(key):
                return None
            return key

        def do_GET(self) -> None:
            t0 = time.perf_counter()
            path = self.path.split("?", 1)[0]
            if path == "/health":
                self._send_json(
                    200,
                    {
                        "service": "forgecache-cas",
                        "version": __version__,
                        "status": "ok",
                        "cache_bytes": cache.total_bytes(),
                    },
                )
                metrics.record("/health", 200, time.perf_counter() - t0)
                return

            if path == "/metrics":
                body = metrics.render_prometheus(cache).encode("utf-8")
                self._send_bytes(200, body, content_type="text/plain; version=0.0.4")
                metrics.record("/metrics", 200, time.perf_counter() - t0)
                return

            key = self._extract_key()
            if key is None:
                self._send_json(404, {"error": "not found"})
                metrics.record("/unknown", 404, time.perf_counter() - t0)
                return

            if not self._authorized():
                metrics.record("/v1/artifacts", 401, time.perf_counter() - t0)
                return

            entry_path = cache._entry_path(key)
            bundle = cache._read_json(entry_path)
            if bundle is None:
                with cache._stats_lock:
                    cache.stats.misses += 1
                self._send_json(404, {"error": "cache miss", "key": key})
                metrics.record("/v1/artifacts", 404, time.perf_counter() - t0)
                return

            with cache._stats_lock:
                cache.stats.hits += 1
            raw = json.dumps(bundle).encode("utf-8")
            extra = {
                "X-Output-Hash": str(bundle["output_hash"]),
                "X-Content-SHA256": str(bundle["sha256"]),
            }
            if "gzip" in self.headers.get("Accept-Encoding", ""):
                raw = gzip.compress(raw, compresslevel=6)
                extra["Content-Encoding"] = "gzip"
            self._send_bytes(200, raw, extra_headers=extra)
            metrics.record("/v1/artifacts", 200, time.perf_counter() - t0)

        def do_HEAD(self) -> None:
            t0 = time.perf_counter()
            key = self._extract_key()
            if key is None:
                self._send_bytes(404, b"", head_only=True)
                metrics.record("/v1/artifacts", 404, time.perf_counter() - t0)
                return
            if not self._authorized():
                metrics.record("/v1/artifacts", 401, time.perf_counter() - t0)
                return
            bundle = cache._read_json(cache._entry_path(key))
            if bundle is None:
                self._send_bytes(404, b"", head_only=True)
                metrics.record("/v1/artifacts", 404, time.perf_counter() - t0)
                return
            self._send_bytes(
                200,
                b"",
                extra_headers={
                    "X-Output-Hash": str(bundle["output_hash"]),
                    "X-Content-SHA256": str(bundle["sha256"]),
                },
                head_only=True,
            )
            metrics.record("/v1/artifacts", 200, time.perf_counter() - t0)

        def do_PUT(self) -> None:
            t0 = time.perf_counter()
            key = self._extract_key()
            if key is None:
                self._send_json(400, {"error": "invalid artifact key"})
                metrics.record("/v1/artifacts", 400, time.perf_counter() - t0)
                return
            if not self._authorized():
                metrics.record("/v1/artifacts", 401, time.perf_counter() - t0)
                return

            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            if self.headers.get("Content-Encoding", "").lower() == "gzip":
                try:
                    raw = gzip.decompress(raw)
                except Exception:
                    self._send_json(400, {"error": "invalid gzip stream"})
                    metrics.record("/v1/artifacts", 400, time.perf_counter() - t0)
                    return

            try:
                bundle = json.loads(raw.decode("utf-8"))
                payload = bundle["payload"]
                output_hash = str(bundle["output_hash"])
            except Exception:
                self._send_json(400, {"error": "bundle must contain payload and output_hash"})
                metrics.record("/v1/artifacts", 400, time.perf_counter() - t0)
                return

            actual_sha = hashlib.sha256(payload.encode("utf-8")).hexdigest()
            declared_sha = self.headers.get("X-Content-SHA256") or bundle.get("sha256")
            if declared_sha and declared_sha != actual_sha:
                metrics.record_checksum_error()
                self._send_json(400, {"error": "sha256 checksum mismatch"})
                metrics.record("/v1/artifacts", 400, time.perf_counter() - t0)
                return

            tmp_src = os.path.join(cache.cache_dir, f"upload_{uuid4()}.json.tmp")
            try:
                with open(tmp_src, "w", encoding="utf-8") as f:
                    f.write(payload)
                cache.store(key, tmp_src, output_hash)
            finally:
                if os.path.exists(tmp_src):
                    os.remove(tmp_src)

            self._send_json(201, {"key": key, "sha256": actual_sha, "stored": True})
            metrics.record("/v1/artifacts", 201, time.perf_counter() - t0)

    return RemoteCASHandler


def create_cas_server(
    host: str,
    port: int,
    cache_dir: str,
    max_bytes: Optional[int] = None,
    auth_token: Optional[str] = None,
) -> ThreadingHTTPServer:
    cache = ArtifactCache(cache_dir, max_bytes=max_bytes)
    metrics = ServerMetrics()
    handler = make_cas_handler(cache, metrics, auth_token=auth_token)
    return ThreadingHTTPServer((host, port), handler)
