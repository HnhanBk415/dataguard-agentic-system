"""Stateful Simulation Engine (BE3): sandbox, DAG scheduler, diff, resources, repair session."""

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
from .repair_session import (
    PinnedRepairSession,
    RevisionSimRecord,
    compare_revision_effects,
)
from .resources import (
    OrderOutstandingState,
    PaymentBalanceState,
    ResourceComponent,
    ResourceEdge,
    ResourceEdgeKind,
    ResourceGraphAnalysis,
    analyze_plan_resources,
    collect_affected_resource_keys,
    compute_plan_footprints,
    find_resource_conflicts,
    localize_impacted_actions,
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
    "OrderOutstandingState",
    "PaymentBalanceState",
    "PinnedRepairSession",
    "ResourceComponent",
    "ResourceEdge",
    "ResourceEdgeKind",
    "ResourceGraphAnalysis",
    "RevisionSimRecord",
    "SandboxSnapshot",
    "ScheduledPlan",
    "Simulator",
    "analyze_plan_resources",
    "capture_domain_state",
    "collect_affected_resource_keys",
    "collect_read_dependencies",
    "compare_revision_effects",
    "compute_plan_footprints",
    "compute_row_changes",
    "execute_plan",
    "export_simulation_snapshot_bundle",
    "find_resource_conflicts",
    "infer_mandatory_dependencies",
    "localize_impacted_actions",
    "revalidate_read_dependencies",
    "schedule_plan",
    "verify_exact_diff_match",
]
