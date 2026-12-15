"""Server-side TaskScope and immutable backend-owned TaskGoal resolution."""

from __future__ import annotations

import hashlib
from datetime import datetime

from dataguard.core.policy_model import Principal, TaskGoal, TaskScope
from dataguard.planner.intent import ClarificationItem, TaskIntent


class ScopeResolutionError(ValueError):
    """Raised when a TaskIntent cannot be safely bound to a server-authorized TaskScope."""

    def __init__(
        self,
        code: str,
        message: str,
        *,
        clarifications: list[ClarificationItem] | None = None,
    ) -> None:
        self.code = code
        self.clarifications = clarifications or []
        super().__init__(message)


def _deterministic_task_id(
    principal: Principal,
    branch_ids: list[str],
    date_start: datetime,
    date_end_exclusive: datetime,
) -> str:
    seed = (
        f"{principal.tenant_id}:{principal.user_id}:"
        f"{','.join(sorted(branch_ids))}:{date_start.isoformat()}:{date_end_exclusive.isoformat()}"
    )
    digest = hashlib.sha256(seed.encode("utf-8")).hexdigest()[:10].upper()
    return f"TASK-{digest}"


def build_task_scope(
    principal: Principal,
    intent: TaskIntent,
    *,
    task_id: str | None = None,
    allow_partial_completion: bool | None = None,
    target_entity_ids: list[str] | None = None,
) -> TaskScope:
    """Resolve an authenticated server-owned TaskScope from Principal and parsed TaskIntent.

    Enforces:
    - No unresolved clarifications (no silent broadening of branch or date scope).
    - Strict branch/tenant containment inside server-authenticated Principal.
    - Backend-owned immutable TaskGoal references.
    """
    if intent.needs_clarification or intent.clarifications:
        codes = ", ".join(item.code.value for item in intent.clarifications)
        raise ScopeResolutionError(
            "CLARIFICATION_REQUIRED",
            f"Task scope requires clarification before planning ({codes}).",
            clarifications=intent.clarifications,
        )

    if not intent.requested_branch_ids:
        raise ScopeResolutionError(
            "MISSING_BRANCH",
            "Task scope requires at least one explicitly specified branch.",
        )

    if intent.date_start is None or intent.date_end_exclusive is None:
        raise ScopeResolutionError(
            "MISSING_DATE_RANGE",
            "Task scope requires explicit timezone-aware date_start and date_end_exclusive.",
        )

    if intent.date_start >= intent.date_end_exclusive:
        raise ScopeResolutionError(
            "INVALID_DATE_RANGE",
            "date_start must be strictly earlier than date_end_exclusive.",
        )

    # Server-side principal branch authorization check (sanitized error; never leaks branch data)
    principal_branches = set(principal.branch_ids)
    requested_unique = list(dict.fromkeys(intent.requested_branch_ids))
    unauthorized = [b for b in requested_unique if b not in principal_branches]
    if unauthorized:
        raise ScopeResolutionError(
            "UNAUTHORIZED_BRANCH",
            "Requested branch scope exceeds authenticated user authority.",
        )

    effective_partial = (
        intent.allow_partial_completion
        if allow_partial_completion is None
        else allow_partial_completion
    )

    resolved_task_id = task_id or _deterministic_task_id(
        principal,
        requested_unique,
        intent.date_start,
        intent.date_end_exclusive,
    )

    branch_suffix = "-".join(sorted(requested_unique))
    day_suffix = intent.date_start.date().isoformat()
    goals: list[TaskGoal] = []
    for spec in intent.goals:
        goals.append(
            TaskGoal(
                goal_id=f"{spec.goal_id}-{branch_suffix}-{day_suffix}",
                description=spec.description,
                required=spec.required,
                target_entity_ids=list(target_entity_ids or []) if spec.required else [],
                allow_partial=effective_partial if spec.required else spec.allow_partial,
            )
        )
    if not goals:
        goals.append(
            TaskGoal(
                goal_id=f"GOAL-RECONCILE-ORDERS-{branch_suffix}-{day_suffix}",
                description="Đối soát và cập nhật các đơn hàng đủ điều kiện theo bằng chứng hợp lệ",
                required=True,
                target_entity_ids=list(target_entity_ids or []),
                allow_partial=effective_partial,
            )
        )

    scope = TaskScope(
        task_id=resolved_task_id,
        tenant_id=principal.tenant_id,
        branch_ids=requested_unique,
        date_start=intent.date_start,
        date_end_exclusive=intent.date_end_exclusive,
        timezone=intent.timezone,
        purpose=intent.purpose,
        goals=goals,
        allow_partial_completion=effective_partial,
    )
    scope.validate_within_principal(principal)
    return scope
