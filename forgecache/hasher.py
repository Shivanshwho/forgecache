import hashlib
import os
from typing import Dict, Optional

from forgecache.models import BuildTarget


def compute_file_digest(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while True:
            chunk = f.read(65536)
            if not chunk:
                break
            h.update(chunk)
    return h.hexdigest()


def compute_target_key(
    target: BuildTarget,
    all_targets: Dict[str, BuildTarget],
    workspace_dir: str,
    env: Dict[str, str],
    dep_output_hashes: Optional[Dict[str, str]] = None,
) -> str:
    """Compute the cache key for a build target (v0.1 baseline implementation)."""
    parts = [target.name, os.path.abspath(workspace_dir)]

    for s in sorted(target.sources):
        st = os.stat(os.path.join(workspace_dir, s))
        parts.append(f"{s}:{st.st_mtime_ns}:{st.st_size}")

    for dep in sorted(target.deps):
        for s in sorted(all_targets[dep].sources):
            st = os.stat(os.path.join(workspace_dir, s))
            parts.append(f"dep:{dep}:{st.st_mtime_ns}:{st.st_size}")

    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()[:24]
