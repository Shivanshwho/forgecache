import argparse
import json

from forgecache.cache_store import ArtifactCache
from forgecache.dag_runner import BuildRunner


def main() -> None:
    parser = argparse.ArgumentParser(prog="forgecache", description="ForgeCache CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    build_p = sub.add_parser("build", help="Run a cached DAG build against a workspace")
    build_p.add_argument("--workspace", required=True, help="Workspace directory containing build_manifest.json")
    build_p.add_argument("--cache-dir", required=True, help="Local cache directory")
    build_p.add_argument("--mode", default="staging", help="BUILD_MODE environment value")
    build_p.add_argument("--workers", type=int, default=4, help="Max worker threads")
    build_p.add_argument("--max-bytes", type=int, default=None, help="Optional LRU disk quota in bytes")

    gc_p = sub.add_parser("gc", help="Run orphan temp-file cleanup and LRU quota enforcement")
    gc_p.add_argument("--cache-dir", required=True, help="Local cache directory")
    gc_p.add_argument("--max-bytes", type=int, default=None, help="Optional LRU disk quota in bytes")
    gc_p.add_argument("--orphan-age", type=float, default=60.0, help="Orphan .tmp age threshold in seconds")

    args = parser.parse_args()
    if args.command == "build":
        cache = ArtifactCache(args.cache_dir, max_bytes=args.max_bytes)
        runner = BuildRunner(args.workspace, cache, max_workers=args.workers)
        summary = runner.run_build(env={"BUILD_MODE": args.mode})
        print(
            json.dumps(
                {
                    "duration_s": round(summary.total_duration_s, 3),
                    "rebuilt": summary.rebuilt_targets,
                    "cached": summary.cached_targets,
                    "cache_bytes": cache.total_bytes(),
                },
                indent=2,
            )
        )
    elif args.command == "gc":
        cache = ArtifactCache(args.cache_dir, max_bytes=args.max_bytes, orphan_max_age_s=args.orphan_age)
        print(json.dumps(cache.gc(), indent=2))


if __name__ == "__main__":
    main()
