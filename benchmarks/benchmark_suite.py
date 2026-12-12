import argparse
import cProfile
import json
import os
import pstats
import shutil
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import asdict, dataclass
from typing import Dict

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

from forgecache.cache_store import ArtifactCache
from forgecache.dag_runner import BuildRunner


@dataclass
class BenchmarkMetrics:
    cold_duration_s: float
    warm_duration_s: float
    phantom_hits_count: int
    relocated_hit_rate_pct: float
    relocated_hits: int
    total_targets: int
    concurrent_corruption_errors: int
    comment_edit_rebuilt_count: int
    comment_edit_duration_s: float


def _copy_fixture(dest: str) -> str:
    src_fixture = os.path.join(REPO_ROOT, "fixtures", "monorepo_12")
    shutil.copytree(src_fixture, dest)
    return dest


def _read_artifact(path: str) -> Dict:
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def run_suite() -> BenchmarkMetrics:
    tmp_root = tempfile.mkdtemp(prefix="forgecache_bench_")
    try:
        cache_dir = os.path.join(tmp_root, "shared_cache")
        ws_a = _copy_fixture(os.path.join(tmp_root, "runner_workspace_a"))
        cache = ArtifactCache(cache_dir)

        env_staging = {"BUILD_MODE": "staging", "FEATURE_FLAGS": "v1", "LOG_FORMAT": "json"}
        env_prod = {"BUILD_MODE": "prod", "FEATURE_FLAGS": "v1", "LOG_FORMAT": "json"}

        runner_a = BuildRunner(ws_a, cache, max_workers=4)
        cold = runner_a.run_build(env=env_staging)
        total_targets = len(runner_a.targets)

        warm = runner_a.run_build(env=env_staging)

        phantom_hits = 0
        prod_build = runner_a.run_build(env=env_prod)
        prod_release = _read_artifact(prod_build.results["release_bundle"].artifact_path)
        if prod_release["env"].get("BUILD_MODE") != "prod":
            phantom_hits += 1

        core_path = os.path.join(ws_a, "src/core_schema.py")
        with open(core_path, "r", encoding="utf-8") as f:
            orig_core = f.read()
        with open(core_path, "w", encoding="utf-8") as f:
            f.write(orig_core.replace('VERSION = "1.0.0"', 'VERSION = "2.0.0"'))

        old_release_hash = prod_build.results["release_bundle"].output_hash
        transitive_build = runner_a.run_build(env=env_prod)
        new_release_hash = transitive_build.results["release_bundle"].output_hash
        if new_release_hash == old_release_hash or transitive_build.results["release_bundle"].cache_hit:
            phantom_hits += 1

        ws_b = os.path.join(tmp_root, "runner_workspace_b_relocated")
        shutil.copytree(ws_a, ws_b, ignore=shutil.ignore_patterns("build_out"))
        future_ts = time.time() + 120.0
        for root, _, filenames in os.walk(ws_b):
            for fn in filenames:
                os.utime(os.path.join(root, fn), (future_ts, future_ts))

        runner_b = BuildRunner(ws_b, cache, max_workers=4)
        relocated = runner_b.run_build(env=env_prod)
        relocated_hits = len(relocated.cached_targets)
        relocated_hit_rate = round((relocated_hits / total_targets) * 100.0, 1)

        race_cache = ArtifactCache(os.path.join(tmp_root, "race_cache"))
        sample_src = os.path.join(tmp_root, "sample_artifact.json")
        sample_payload = json.dumps({"target": "api_service", "payload": "x" * 16384}, indent=2)
        with open(sample_src, "w", encoding="utf-8") as f:
            f.write(sample_payload)

        corruption_errors = 0
        stop_event = threading.Event()
        keys = [f"shared_key_{i:02d}" for i in range(6)]

        def _writer_loop() -> int:
            errs = 0
            for _ in range(3):
                for k in keys:
                    try:
                        race_cache.store(k, sample_src, "deadbeef1234", slow_flush=True)
                    except Exception:
                        errs += 1
            return errs

        def _reader_loop(reader_id: int) -> int:
            errs = 0
            dest = os.path.join(tmp_root, f"reader_{reader_id}", "artifact.json")
            while not stop_event.is_set():
                for k in keys:
                    try:
                        out_hash = race_cache.lookup(k, dest)
                        if out_hash is not None:
                            _read_artifact(dest)
                    except Exception:
                        errs += 1
                time.sleep(0.004)
            return errs

        with ThreadPoolExecutor(max_workers=8) as pool:
            reader_futs = [pool.submit(_reader_loop, i) for i in range(6)]
            writer_futs = [pool.submit(_writer_loop) for _ in range(2)]
            for wf in as_completed(writer_futs):
                corruption_errors += wf.result()
            stop_event.set()
            for rf in as_completed(reader_futs):
                corruption_errors += rf.result()

        core_b = os.path.join(ws_b, "src/core_schema.py")
        with open(core_b, "a", encoding="utf-8") as f:
            f.write("\n# Non-functional comment added in PR\n")

        comment_build = runner_b.run_build(env=env_prod)
        if "core_schema" not in comment_build.rebuilt_targets:
            rebuilt_count = total_targets
        else:
            rebuilt_count = len(comment_build.rebuilt_targets)

        return BenchmarkMetrics(
            cold_duration_s=round(cold.total_duration_s, 3),
            warm_duration_s=round(warm.total_duration_s, 3),
            phantom_hits_count=phantom_hits,
            relocated_hit_rate_pct=relocated_hit_rate,
            relocated_hits=relocated_hits,
            total_targets=total_targets,
            concurrent_corruption_errors=corruption_errors,
            comment_edit_rebuilt_count=rebuilt_count,
            comment_edit_duration_s=round(comment_build.total_duration_s, 3),
        )
    finally:
        shutil.rmtree(tmp_root, ignore_errors=True)


def print_report(m: BenchmarkMetrics) -> bool:
    checks = [
        ("Phantom Cache Hits == 0", m.phantom_hits_count == 0, f"{m.phantom_hits_count} stale hits"),
        ("Relocated Workspace Hit Rate == 100%", m.relocated_hits == m.total_targets, f"{m.relocated_hits}/{m.total_targets} ({m.relocated_hit_rate_pct}%)"),
        ("Concurrent Cache Corruptions == 0", m.concurrent_corruption_errors == 0, f"{m.concurrent_corruption_errors} errors"),
        ("Early-Cutoff Rebuilt Targets <= 2", m.comment_edit_rebuilt_count <= 2, f"{m.comment_edit_rebuilt_count}/{m.total_targets} rebuilt"),
        ("Early-Cutoff Duration < 0.55 s", m.comment_edit_duration_s < 0.55, f"{m.comment_edit_duration_s} s"),
        ("Cold Build Wall Time < 1.05 s", m.cold_duration_s < 1.05, f"{m.cold_duration_s} s"),
        ("Warm Verification Time < 0.25 s", m.warm_duration_s < 0.25, f"{m.warm_duration_s} s"),
    ]
    print("\n=== ForgeCache Core Benchmark Suite ===")
    print("-" * 70)
    all_pass = True
    for label, passed, val in checks:
        status = "PASS" if passed else "FAIL"
        if not passed:
            all_pass = False
        print(f"[{status}] {label:<38} -> {val}")
    print("-" * 70)
    print(f"OVERALL: {'ALL SLAS PASSED' if all_pass else 'SLA VIOLATIONS DETECTED'}")
    return all_pass


def main() -> None:
    parser = argparse.ArgumentParser(description="Run ForgeCache benchmark suite.")
    parser.add_argument("--profile", action="store_true", help="Print top cProfile hotspots")
    parser.add_argument("--json-out", type=str, default="", help="Save metrics JSON")
    args = parser.parse_args()

    if args.profile:
        profiler = cProfile.Profile()
        profiler.enable()
        metrics = run_suite()
        profiler.disable()
        print_report(metrics)
        print("\n=== Top 15 cProfile Hotspots (Cumulative Time) ===")
        pstats.Stats(profiler).sort_stats("cumtime").print_stats(15)
    else:
        metrics = run_suite()
        print_report(metrics)

    if args.json_out:
        with open(args.json_out, "w", encoding="utf-8") as f:
            json.dump(asdict(metrics), f, indent=2)


if __name__ == "__main__":
    main()
