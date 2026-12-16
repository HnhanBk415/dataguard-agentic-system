"""Stateful Simulation Engine (BE3): isolated SQLite sandbox, DAG scheduler, diff, kernel."""

from .diff import (
    TRACKED_DOMAIN_TABLES,
    DomainStateSnapshot,
    DriftItem,
    DriftReport,
    capture_domain_state,
    collect_read_dependencies,
    compute_row_changes,
    export_simulation_snapshot_bundle,
    revalidate_read_dependencies,
    verify_exact_diff_match,
)
from .kernel import Simulator, execute_plan
from .resources import (
    collect_affected_resource_keys,
    compute_plan_footprints,
    find_resource_conflicts,
)
from .sandbox import SandboxSnapshot
from .scheduler import (
    CyclicDependencyError,
    ScheduledPlan,
    infer_mandatory_dependencies,
    schedule_plan,
)

__all__ = [
    "TRACKED_DOMAIN_TABLES",
    "CyclicDependencyError",
    "DomainStateSnapshot",
    "DriftItem",
    "DriftReport",
    "SandboxSnapshot",
    "ScheduledPlan",
    "Simulator",
    "capture_domain_state",
    "collect_affected_resource_keys",
    "collect_read_dependencies",
    "compute_plan_footprints",
    "compute_row_changes",
    "execute_plan",
    "export_simulation_snapshot_bundle",
    "find_resource_conflicts",
    "infer_mandatory_dependencies",
    "revalidate_read_dependencies",
    "schedule_plan",
    "verify_exact_diff_match",
]
