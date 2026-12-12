import hashlib
import json
import os
import time
from typing import Dict, List, Optional

from forgecache.cache_store import ArtifactCache
from forgecache.hasher import compute_target_key
from forgecache.models import BuildSummary, BuildTarget, TargetResult
from forgecache.scheduler import run_dag


def strip_comments(source_text: str) -> str:
    """Normalize Python source by stripping comment-only lines and trailing whitespace."""
    kept: List[str] = []
    for line in source_text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        kept.append(line.rstrip())
    return "\n".join(kept)


def load_manifest(workspace_dir: str) -> Dict[str, BuildTarget]:
    manifest_path = os.path.join(workspace_dir, "build_manifest.json")
    with open(manifest_path, "r", encoding="utf-8") as f:
        raw = json.load(f)
    targets: Dict[str, BuildTarget] = {}
    for item in raw["targets"]:
        t = BuildTarget(
            name=item["name"],
            sources=item["sources"],
            deps=item.get("deps", []),
            env_keys=item.get("env_keys", []),
            build_cost_s=float(item.get("build_cost_s", 0.14)),
            output_file=item.get("output_file", "artifact.json"),
        )
        targets[t.name] = t
    return targets


class BuildRunner:
    """Executes monorepo build DAG with shared artifact caching."""

    def __init__(
        self,
        workspace_dir: str,
        cache: ArtifactCache,
        output_dir: Optional[str] = None,
        max_workers: int = 4,
        slow_cache_flush: bool = False,
    ):
        self.workspace_dir = os.path.abspath(workspace_dir)
        self.cache = cache
        self.output_dir = output_dir or os.path.join(self.workspace_dir, "build_out")
        self.max_workers = max_workers
        self.slow_cache_flush = slow_cache_flush
        self.targets = load_manifest(self.workspace_dir)

    def _compile_target(
        self,
        target: BuildTarget,
        env: Dict[str, str],
        dep_results: Dict[str, TargetResult],
        dest_file: str,
    ) -> str:
        """Simulate deterministic target compilation/bundling."""
        time.sleep(target.build_cost_s)

        normalized_sources: Dict[str, str] = {}
        for rel_src in sorted(target.sources):
            full_path = os.path.join(self.workspace_dir, rel_src)
            with open(full_path, "r", encoding="utf-8") as f:
                normalized_sources[rel_src] = strip_comments(f.read())

        selected_env = {k: env.get(k, "") for k in sorted(target.env_keys)}
        upstream_outputs = {
            dep: dep_results[dep].output_hash for dep in sorted(target.deps)
        }

        artifact_body = {
            "target": target.name,
            "env": selected_env,
            "upstream_outputs": upstream_outputs,
            "normalized_code": normalized_sources,
        }
        canonical = json.dumps(artifact_body, sort_keys=True, indent=2)
        output_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()

        os.makedirs(os.path.dirname(dest_file), exist_ok=True)
        with open(dest_file, "w", encoding="utf-8") as f:
            f.write(canonical)

        return output_hash

    def run_build(self, env: Optional[Dict[str, str]] = None) -> BuildSummary:
        build_env = dict(env or {})
        execution_counts: Dict[str, int] = {name: 0 for name in self.targets}
        t0 = time.perf_counter()

        def _build_one(target: BuildTarget, completed: Dict[str, TargetResult]) -> TargetResult:
            t_start = time.perf_counter()
            dep_output_hashes = {dep: completed[dep].output_hash for dep in target.deps}
            cache_key = compute_target_key(
                target,
                self.targets,
                self.workspace_dir,
                build_env,
                dep_output_hashes=dep_output_hashes,
            )
            dest_file = os.path.join(self.output_dir, target.name, target.output_file)

            cached_output_hash = self.cache.lookup(cache_key, dest_file)
            if cached_output_hash is not None:
                return TargetResult(
                    target=target.name,
                    cache_key=cache_key,
                    cache_hit=True,
                    output_hash=cached_output_hash,
                    artifact_path=dest_file,
                    duration_s=time.perf_counter() - t_start,
                )

            execution_counts[target.name] += 1
            output_hash = self._compile_target(target, build_env, completed, dest_file)
            self.cache.store(cache_key, dest_file, output_hash, slow_flush=self.slow_cache_flush)
            return TargetResult(
                target=target.name,
                cache_key=cache_key,
                cache_hit=False,
                output_hash=output_hash,
                artifact_path=dest_file,
                duration_s=time.perf_counter() - t_start,
            )

        results = run_dag(self.targets, _build_one, max_workers=self.max_workers)
        elapsed = time.perf_counter() - t0
        rebuilt = sorted([n for n, r in results.items() if not r.cache_hit])
        cached = sorted([n for n, r in results.items() if r.cache_hit])

        return BuildSummary(
            results=results,
            rebuilt_targets=rebuilt,
            cached_targets=cached,
            total_duration_s=elapsed,
            execution_counts=execution_counts,
        )
