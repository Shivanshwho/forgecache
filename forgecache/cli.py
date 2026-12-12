import argparse
import json

from forgecache.cache_store import ArtifactCache
from forgecache.dag_runner import BuildRunner
from forgecache.remote_client import RemoteCacheClient, TwoTierArtifactCache
from forgecache.remote_server import create_cas_server


def main() -> None:
    parser = argparse.ArgumentParser(prog="forgecache", description="ForgeCache CLI")
    sub = parser.add_subparsers(dest="command", required=True)

    build_p = sub.add_parser("build", help="Run a cached DAG build against a workspace")
    build_p.add_argument("--workspace", required=True, help="Workspace directory containing build_manifest.json")
    build_p.add_argument("--cache-dir", required=True, help="Local L1 cache directory")
    build_p.add_argument("--mode", default="staging", help="BUILD_MODE environment value")
    build_p.add_argument("--workers", type=int, default=4, help="Max worker threads")
    build_p.add_argument("--max-bytes", type=int, default=None, help="Optional L1 LRU disk quota in bytes")
    build_p.add_argument("--remote-url", default="", help="Optional L2 remote HTTP CAS URL")
    build_p.add_argument("--remote-token", default="", help="Optional Bearer token for L2 remote CAS")

    gc_p = sub.add_parser("gc", help="Run orphan temp-file cleanup and LRU quota enforcement")
    gc_p.add_argument("--cache-dir", required=True, help="Local cache directory")
    gc_p.add_argument("--max-bytes", type=int, default=None, help="Optional LRU disk quota in bytes")
    gc_p.add_argument("--orphan-age", type=float, default=60.0, help="Orphan .tmp age threshold in seconds")

    srv_p = sub.add_parser("serve", help="Run the L2 Remote HTTP CAS server")
    srv_p.add_argument("--host", default="127.0.0.1", help="Bind host")
    srv_p.add_argument("--port", type=int, default=8085, help="Bind port")
    srv_p.add_argument("--cache-dir", required=True, help="Server cache storage directory")
    srv_p.add_argument("--max-bytes", type=int, default=None, help="Optional server LRU quota in bytes")
    srv_p.add_argument("--token", default="", help="Optional Bearer auth token")

    args = parser.parse_args()
    if args.command == "build":
        local_cache = ArtifactCache(args.cache_dir, max_bytes=args.max_bytes)
        cache = local_cache
        if args.remote_url:
            client = RemoteCacheClient(args.remote_url, auth_token=args.remote_token or None)
            cache = TwoTierArtifactCache(local_cache, client)
        runner = BuildRunner(args.workspace, cache, max_workers=args.workers)
        summary = runner.run_build(env={"BUILD_MODE": args.mode})
        print(
            json.dumps(
                {
                    "duration_s": round(summary.total_duration_s, 3),
                    "rebuilt": summary.rebuilt_targets,
                    "cached": summary.cached_targets,
                    "l1_bytes": local_cache.total_bytes(),
                },
                indent=2,
            )
        )
    elif args.command == "gc":
        cache = ArtifactCache(args.cache_dir, max_bytes=args.max_bytes, orphan_max_age_s=args.orphan_age)
        print(json.dumps(cache.gc(), indent=2))
    elif args.command == "serve":
        server = create_cas_server(
            host=args.host,
            port=args.port,
            cache_dir=args.cache_dir,
            max_bytes=args.max_bytes,
            auth_token=args.token or None,
        )
        print(f"ForgeCache CAS server listening on http://{args.host}:{args.port}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            server.shutdown()


if __name__ == "__main__":
    main()
