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
    """Compute a hermetic, relocatable early-cutoff cache key for a build target."""
    dep_hashes = dep_output_hashes or {}
    parts = [target.name]

    for rel_src in sorted(target.sources):
        digest = compute_file_digest(os.path.join(workspace_dir, rel_src))
        parts.append(f"src:{rel_src}={digest}")

    for key in sorted(target.env_keys):
        parts.append(f"env:{key}={env.get(key, '')}")

    for dep in sorted(target.deps):
        parts.append(f"dep:{dep}={dep_hashes[dep]}")

    return hashlib.sha256("\0".join(parts).encode("utf-8")).hexdigest()[:24]
