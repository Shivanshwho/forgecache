from dataclasses import dataclass, field
from typing import Dict, List


@dataclass
class BuildTarget:
    name: str
    sources: List[str]
    deps: List[str] = field(default_factory=list)
    env_keys: List[str] = field(default_factory=list)
    build_cost_s: float = 0.14
    output_file: str = "artifact.json"


@dataclass
class TargetResult:
    target: str
    cache_key: str
    cache_hit: bool
    output_hash: str
    artifact_path: str
    duration_s: float


@dataclass
class BuildSummary:
    results: Dict[str, TargetResult]
    rebuilt_targets: List[str]
    cached_targets: List[str]
    total_duration_s: float
    execution_counts: Dict[str, int]
