from dataclasses import dataclass
import os
import time
from typing import Iterable, List, Optional, Set, Tuple


@dataclass
class CacheStats:
    hits: int = 0
    misses: int = 0
    stores: int = 0
    evictions: int = 0
    bytes_evicted: int = 0
    orphans_removed: int = 0


def touch_entry(path: str) -> None:
    """Update entry access/modification timestamps to mark it recently used."""
    try:
        now = time.time()
        os.utime(path, (now, now))
    except FileNotFoundError:
        pass


def compute_cache_bytes(cache_dir: str) -> int:
    total = 0
    for fn in os.listdir(cache_dir):
        if not fn.endswith(".json"):
            continue
        p = os.path.join(cache_dir, fn)
        try:
            total += os.path.getsize(p)
        except FileNotFoundError:
            continue
    return total


def enforce_lru_quota(
    cache_dir: str,
    max_bytes: int,
    protected_filenames: Optional[Iterable[str]] = None,
) -> Tuple[int, int]:
    """Evict least-recently-used *.json cache entries until total size <= max_bytes."""
    protected: Set[str] = set(protected_filenames or ())
    entries: List[Tuple[int, int, str, str]] = []
    total_bytes = 0

    for fn in os.listdir(cache_dir):
        if not fn.endswith(".json"):
            continue
        full = os.path.join(cache_dir, fn)
        try:
            st = os.stat(full)
        except FileNotFoundError:
            continue
        total_bytes += st.st_size
        entries.append((st.st_mtime_ns, st.st_size, fn, full))

    if total_bytes <= max_bytes:
        return 0, 0

    # Oldest mtime_ns first (LRU order)
    entries.sort(key=lambda item: item[0])
    evicted_count = 0
    evicted_bytes = 0

    for _, size, fn, full in entries:
        if total_bytes <= max_bytes:
            break
        if fn in protected:
            continue
        try:
            os.remove(full)
            total_bytes -= size
            evicted_count += 1
            evicted_bytes += size
        except FileNotFoundError:
            continue

    return evicted_count, evicted_bytes


def cleanup_orphan_temps(cache_dir: str, max_age_s: float = 60.0) -> int:
    """Remove abandoned *.tmp staging files older than max_age_s without touching active writes."""
    now = time.time()
    removed = 0
    for fn in os.listdir(cache_dir):
        if not fn.endswith(".tmp"):
            continue
        full = os.path.join(cache_dir, fn)
        try:
            age_s = now - os.path.getmtime(full)
            if age_s >= max_age_s:
                os.remove(full)
                removed += 1
        except FileNotFoundError:
            continue
    return removed
