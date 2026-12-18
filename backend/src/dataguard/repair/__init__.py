"""EPCR (Evidence-Grounded Policy-Constrained Plan Repair) package."""

from dataguard.repair.candidates import summarize_candidates
from dataguard.repair.constraints import RepairConstraintContext, extract_constraints
from dataguard.repair.localize import FaultLocalization, localize_faults
from dataguard.repair.loop import RepairLoopOutcome, run_repair_loop
from dataguard.repair.operators import (
    ALL_REPAIR_OPERATORS,
    build_adjust_edit,
    build_defer_edit,
    build_remove_edit,
    build_replace_edit,
    build_split_edit,
)
from dataguard.repair.optimizer import solve

__all__ = [
    "ALL_REPAIR_OPERATORS",
    "FaultLocalization",
    "RepairConstraintContext",
    "RepairLoopOutcome",
    "build_adjust_edit",
    "build_defer_edit",
    "build_remove_edit",
    "build_replace_edit",
    "build_split_edit",
    "extract_constraints",
    "localize_faults",
    "run_repair_loop",
    "solve",
    "summarize_candidates",
]
