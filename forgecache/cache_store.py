import hashlib
import json
import os
import threading
import time
from typing import Dict, Optional
from uuid import uuid4

from forgecache.eviction import (
    CacheStats,
    cleanup_orphan_temps,
    compute_cache_bytes,
    enforce_lru_quota,
    touch_entry,
)


class ArtifactCache:
    """Lock-free atomic checksummed filesystem cache with bounded LRU eviction and orphan GC."""

    def __init__(
        self,
        cache_dir: str,
        max_bytes: Optional[int] = None,
        orphan_max_age_s: float = 60.0,
    ):
        self.cache_dir = cache_dir
        self.max_bytes = max_bytes
        self.orphan_max_age_s = orphan_max_age_s
        self.stats = CacheStats()
        self._stats_lock = threading.Lock()
        self._evict_lock = threading.Lock()
        os.makedirs(self.cache_dir, exist_ok=True)

    def _entry_path(self, key: str) -> str:
        return os.path.join(self.cache_dir, f"{key}.json")

    def _sha256(self, text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def _read_json(self, path: str) -> Optional[dict]:
        try:
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
        except FileNotFoundError:
            return None

    def _restore_file(self, dest_file: str, raw: str) -> None:
        json.loads(raw)
        os.makedirs(os.path.dirname(dest_file), exist_ok=True)
        with open(dest_file, "w", encoding="utf-8") as f:
            f.write(raw)

    def _write_chunks(self, path: str, text: str, slow_flush: bool) -> None:
        mid = max(1, len(text) // 2)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text[:mid])
            f.flush()
            if slow_flush:
                time.sleep(0.03)
            f.write(text[mid:])
            f.flush()
            os.fsync(f.fileno())

    def lookup(self, key: str, dest_file: str) -> Optional[str]:
        path = self._entry_path(key)
        bundle = self._read_json(path)
        if bundle is None:
            with self._stats_lock:
                self.stats.misses += 1
            return None
        if self._sha256(bundle["payload"]) != bundle["sha256"]:
            raise ValueError(f"Corrupt cache entry for key {key}")
        self._restore_file(dest_file, bundle["payload"])
        touch_entry(path)
        with self._stats_lock:
            self.stats.hits += 1
        return str(bundle["output_hash"])

    def store(self, key: str, src_file: str, output_hash: str, slow_flush: bool = False) -> None:
        with open(src_file, "r", encoding="utf-8") as f:
            data = f.read()
        meta = {
            "key": key,
            "output_hash": output_hash,
            "sha256": self._sha256(data),
            "payload": data,
        }
        path = self._entry_path(key)
        tmp = f"{path}.{uuid4()}.tmp"
        self._write_chunks(tmp, json.dumps(meta), slow_flush)
        os.replace(tmp, path)
        with self._stats_lock:
            self.stats.stores += 1
        if self.max_bytes is not None:
            with self._evict_lock:
                evicted, freed = enforce_lru_quota(
                    self.cache_dir,
                    self.max_bytes,
                    protected_filenames=[os.path.basename(path)],
                )
                with self._stats_lock:
                    self.stats.evictions += evicted
                    self.stats.bytes_evicted += freed

    def gc(self, max_age_s: Optional[float] = None) -> Dict[str, int]:
        """Sweep stale orphan .tmp files and enforce quota if configured."""
        age = self.orphan_max_age_s if max_age_s is None else max_age_s
        orphans = cleanup_orphan_temps(self.cache_dir, max_age_s=age)
        evicted, freed = (0, 0)
        if self.max_bytes is not None:
            with self._evict_lock:
                evicted, freed = enforce_lru_quota(self.cache_dir, self.max_bytes)
        with self._stats_lock:
            self.stats.orphans_removed += orphans
            self.stats.evictions += evicted
            self.stats.bytes_evicted += freed
        return {
            "orphans_removed": orphans,
            "evictions": evicted,
            "bytes_evicted": freed,
            "current_bytes": compute_cache_bytes(self.cache_dir),
        }

    def total_bytes(self) -> int:
        return compute_cache_bytes(self.cache_dir)
