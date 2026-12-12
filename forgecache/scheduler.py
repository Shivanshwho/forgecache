from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, as_completed, wait
from typing import Callable, Dict, List, Tuple

from forgecache.models import BuildTarget, TargetResult


def build_dependency_graph(
    targets: Dict[str, BuildTarget],
) -> Tuple[Dict[str, int], Dict[str, List[str]], List[str]]:
    in_degree = {name: len(t.deps) for name, t in targets.items()}
    dependents: Dict[str, List[str]] = {name: [] for name in targets}
    for name, t in targets.items():
        for dep in t.deps:
            dependents[dep].append(name)
    ready = sorted(name for name, deg in in_degree.items() if deg == 0)
    return in_degree, dependents, ready


def unlock_dependents(
    done_name: str, remaining: Dict[str, int], dependents: Dict[str, List[str]], ready: List[str]
) -> None:
    for child in sorted(dependents[done_name]):
        remaining[child] -= 1
        if remaining[child] == 0:
            ready.append(child)


def topological_levels(targets: Dict[str, BuildTarget]) -> List[List[str]]:
    in_degree, dependents, ready = build_dependency_graph(targets)
    levels: List[List[str]] = []
    visited = 0

    while ready:
        levels.append(ready)
        visited += len(ready)
        next_ready: List[str] = []
        for name in ready:
            unlock_dependents(name, in_degree, dependents, next_ready)
        ready = sorted(next_ready)

    if visited != len(targets):
        raise ValueError("Cycle detected in build target graph")
    return levels


def run_dag(
    targets: Dict[str, BuildTarget],
    build_fn: Callable[[BuildTarget, Dict[str, TargetResult]], TargetResult],
    max_workers: int = 4,
) -> Dict[str, TargetResult]:
    """Execute DAG targets dynamically using a FIRST_COMPLETED ready-queue."""
    results: Dict[str, TargetResult] = {}

    def submit(pool: ThreadPoolExecutor, names: List[str], active: Dict) -> None:
        while names and len(active) < max_workers:
            n = names.pop(0)
            active[pool.submit(build_fn, targets[n], dict(results))] = n

    remaining, children, ready = build_dependency_graph(targets)
    active: Dict = {}

    with ThreadPoolExecutor(max_workers=max_workers) as pool:
        while ready or active:
            submit(pool, ready, active)
            done, _ = wait(active, return_when=FIRST_COMPLETED)
            for future in done:
                name = active.pop(future)
                results[name] = future.result()
                unlock_dependents(name, remaining, children, ready)

    return results
