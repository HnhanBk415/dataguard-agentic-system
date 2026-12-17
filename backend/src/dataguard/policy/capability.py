"""Evidence capability and relation enforcement (Sprint 1 BE-02 v1; full graph in S3 BE-10)."""

from __future__ import annotations

import json
import sqlite3
from typing import Any

from dataguard.core.evidence import EvidenceEligibility, EvidenceRelation
from dataguard.core.plan import Action, OrderPaymentStatus, WriteToolName
from dataguard.core.policy_model import EffectivePolicy, TaskScope
from dataguard.core.violation import EditOp, Violation, ViolationCode, ViolationStage

_ALLOCATION_ELIGIBLE_STATES: frozenset[str] = frozenset(
    {
        EvidenceEligibility.VERIFIED_FOR_ALLOCATION.value,
        EvidenceEligibility.CONFIRMED_MANUAL.value,
    }
)

_TOOL_REQUIRED_USES: dict[WriteToolName, frozenset[str]] = {
    WriteToolName.ALLOCATE_PAYMENT: frozenset({"allocation", "reconciliation"}),
    WriteToolName.UPDATE_PAYMENT_STATUS: frozenset(
        {"allocation", "reconciliation", "status_update", "review"}
    ),
    WriteToolName.LINK_SOURCE_RECORD: frozenset(
        {"reconciliation", "source_linking", "allocation"}
    ),
    WriteToolName.CREATE_REVIEW_CASE: frozenset(
        {"reconciliation", "review", "allocation", "audit"}
    ),
}


def _table_exists(conn: sqlite3.Connection, table_name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?",
        (table_name,),
    ).fetchone()
    return row is not None


def _parse_json_str_list(raw: Any) -> list[str]:
    if isinstance(raw, list):
        return [str(item) for item in raw]
    if not isinstance(raw, str) or not raw.strip():
        return []
    try:
        parsed = json.loads(raw)
    except Exception:
        return []
    if not isinstance(parsed, list):
        return []
    return [str(item) for item in parsed]


def _allowed_uses_satisfy(
    allowed_uses: set[str],
    tool: WriteToolName,
    scope: TaskScope,
    args: dict[str, Any],
) -> bool:
    if not allowed_uses:
        return False
    tool_uses = _TOOL_REQUIRED_USES[tool]
    if not (allowed_uses & tool_uses):
        return False
    if (
        tool == WriteToolName.UPDATE_PAYMENT_STATUS
        and str(args.get("status", "")) == OrderPaymentStatus.PAID.value
        and not (allowed_uses & {"allocation", "reconciliation", "status_update"})
    ):
        return False
    if scope.purpose != "reconciliation" and scope.purpose not in allowed_uses:
        return False
    return True


def verify_action_evidence(
    action: Action,
    policy: EffectivePolicy,
    scope: TaskScope,
    conn: sqlite3.Connection,
    *,
    linked_payments_by_order: dict[str, set[str]] | None = None,
) -> list[Violation]:
    """Verify evidence existence, scope, capability, eligibility, pair link, and amount bound."""
    try:
        write_tool = WriteToolName(action.tool)
    except ValueError:
        return []

    if not action.evidence_ids:
        return []

    if not _table_exists(conn, "evidence"):
        return [
            Violation(
                code=ViolationCode.MISSING_EVIDENCE,
                stage=ViolationStage.PROVENANCE,
                action_id=action.action_id,
                rule_id="EVIDENCE_REGISTRY_UNAVAILABLE",
                repairable=True,
                allowed_repair_ops=[EditOp.ADJUST, EditOp.REPLACE, EditOp.DEFER, EditOp.REMOVE],
                sanitized_detail="Authoritative evidence registry table is unavailable.",
                evidence_ids=list(action.evidence_ids),
            )
        ]

    violations: list[Violation] = []
    allowed_branches = set(scope.branch_ids) & set(policy.branch_ids)
    verified_allocation_evidence_count = 0

    for ev_id in action.evidence_ids:
        row = conn.execute(
            """
            SELECT evidence_id, tenant_id, branch_scope_json, relation, payment_id, order_id,
                   amount_bound_vnd, classification, allowed_uses_json, eligibility,
                   evidence_version, revoked
            FROM evidence
            WHERE evidence_id = ?
            """,
            (ev_id,),
        ).fetchone()

        if row is None:
            violations.append(
                Violation(
                    code=ViolationCode.MISSING_EVIDENCE,
                    stage=ViolationStage.PROVENANCE,
                    action_id=action.action_id,
                    rule_id="EVIDENCE_EXISTS",
                    repairable=True,
                    allowed_repair_ops=[
                        EditOp.ADJUST,
                        EditOp.REPLACE,
                        EditOp.DEFER,
                        EditOp.REMOVE,
                    ],
                    sanitized_detail=f"Evidence reference '{ev_id}' was not found.",
                    evidence_ids=[ev_id],
                )
            )
            continue

        # 1. Tenant & branch scope isolation (never leak out-of-scope details)
        if row["tenant_id"] != scope.tenant_id or row["tenant_id"] != policy.tenant_id:
            violations.append(
                Violation(
                    code=ViolationCode.TENANT_OUT_OF_SCOPE,
                    stage=ViolationStage.PROVENANCE,
                    action_id=action.action_id,
                    rule_id="EVIDENCE_TENANT_SCOPE",
                    repairable=False,
                    sanitized_detail="Referenced evidence is outside authorized tenant scope.",
                )
            )
            continue

        ev_branches = _parse_json_str_list(row["branch_scope_json"])
        if not ev_branches or not set(ev_branches).issubset(allowed_branches):
            violations.append(
                Violation(
                    code=ViolationCode.BRANCH_OUT_OF_SCOPE,
                    stage=ViolationStage.PROVENANCE,
                    action_id=action.action_id,
                    rule_id="EVIDENCE_BRANCH_SCOPE",
                    repairable=False,
                    sanitized_detail="Referenced evidence is outside authorized branch scope.",
                )
            )
            continue

        # 2. Revocation and hard INELIGIBLE/REVOKED state check
        revoked = bool(row["revoked"])
        eligibility = str(row["eligibility"])
        relation = str(row["relation"])

        if revoked or eligibility in (
            EvidenceEligibility.REVOKED.value,
            EvidenceEligibility.INELIGIBLE.value,
        ):
            violations.append(
                Violation(
                    code=ViolationCode.INELIGIBLE_EVIDENCE,
                    stage=ViolationStage.PROVENANCE,
                    action_id=action.action_id,
                    rule_id="EVIDENCE_NOT_REVOKED",
                    resource_keys=[f"evidence:{ev_id}"],
                    repairable=True,
                    allowed_repair_ops=[
                        EditOp.ADJUST,
                        EditOp.REPLACE,
                        EditOp.DEFER,
                        EditOp.REMOVE,
                    ],
                    sanitized_detail=f"Evidence '{ev_id}' is revoked or marked ineligible.",
                    evidence_ids=[ev_id],
                )
            )
            continue

        # 3. Allowed uses capability check
        allowed_uses = set(_parse_json_str_list(row["allowed_uses_json"]))
        if not _allowed_uses_satisfy(allowed_uses, write_tool, scope, action.args):
            violations.append(
                Violation(
                    code=ViolationCode.CAPABILITY_DENIED,
                    stage=ViolationStage.PROVENANCE,
                    action_id=action.action_id,
                    rule_id="EVIDENCE_ALLOWED_USES",
                    resource_keys=[f"evidence:{ev_id}"],
                    repairable=True,
                    allowed_repair_ops=[EditOp.REPLACE, EditOp.DEFER, EditOp.REMOVE],
                    sanitized_detail=(
                        f"Evidence '{ev_id}' capability does not permit tool '{write_tool.value}'."
                    ),
                    evidence_ids=[ev_id],
                )
            )
            continue

        # 4. Tool-specific relation, eligibility, exact target link, and amount bound checks
        ev_payment_id = row["payment_id"]
        ev_order_id = row["order_id"]
        ev_bound = row["amount_bound_vnd"]

        if write_tool == WriteToolName.ALLOCATE_PAYMENT:
            if relation == EvidenceRelation.AMOUNT_DATE_HEURISTIC.value:
                violations.append(
                    Violation(
                        code=ViolationCode.INELIGIBLE_EVIDENCE,
                        stage=ViolationStage.PROVENANCE,
                        action_id=action.action_id,
                        rule_id="EVIDENCE_NO_HEURISTIC_ALLOCATION",
                        resource_keys=[f"evidence:{ev_id}"],
                        repairable=True,
                        allowed_repair_ops=[EditOp.REPLACE, EditOp.DEFER, EditOp.REMOVE],
                        sanitized_detail=(
                            f"Heuristic evidence '{ev_id}' cannot back payment allocation; "
                            f"manual review required."
                        ),
                        evidence_ids=[ev_id],
                    )
                )
                continue

            if eligibility not in _ALLOCATION_ELIGIBLE_STATES:
                violations.append(
                    Violation(
                        code=ViolationCode.INELIGIBLE_EVIDENCE,
                        stage=ViolationStage.PROVENANCE,
                        action_id=action.action_id,
                        rule_id="EVIDENCE_ALLOCATION_ELIGIBILITY",
                        resource_keys=[f"evidence:{ev_id}"],
                        repairable=True,
                        allowed_repair_ops=[EditOp.REPLACE, EditOp.DEFER, EditOp.REMOVE],
                        sanitized_detail=(
                            f"Evidence '{ev_id}' has eligibility '{eligibility}' and cannot "
                            f"authorize fund allocation."
                        ),
                        evidence_ids=[ev_id],
                    )
                )
                continue

            target_payment = str(action.args["payment_id"])
            target_order = str(action.args["order_id"])
            if ev_payment_id != target_payment or ev_order_id != target_order:
                violations.append(
                    Violation(
                        code=ViolationCode.PROVENANCE_VIOLATION,
                        stage=ViolationStage.PROVENANCE,
                        action_id=action.action_id,
                        rule_id="EVIDENCE_EXACT_PAIR_MATCH",
                        resource_keys=[
                            f"evidence:{ev_id}",
                            f"payment:{target_payment}",
                            f"order:{target_order}",
                        ],
                        repairable=True,
                        allowed_repair_ops=[
                            EditOp.ADJUST,
                            EditOp.REPLACE,
                            EditOp.DEFER,
                            EditOp.REMOVE,
                        ],
                        sanitized_detail=(
                            f"Evidence '{ev_id}' does not link exact pair "
                            f"({target_payment}, {target_order})."
                        ),
                        evidence_ids=[ev_id],
                    )
                )
                continue

            requested_vnd = int(action.args["amount_vnd"])
            if ev_bound is not None and requested_vnd > int(ev_bound):
                excess = requested_vnd - int(ev_bound)
                violations.append(
                    Violation(
                        code=ViolationCode.CAPABILITY_DENIED,
                        stage=ViolationStage.PROVENANCE,
                        action_id=action.action_id,
                        rule_id="EVIDENCE_AMOUNT_BOUND",
                        resource_keys=[f"evidence:{ev_id}"],
                        magnitude=excess,
                        repairable=True,
                        allowed_repair_ops=[EditOp.ADJUST, EditOp.REPLACE, EditOp.REMOVE],
                        sanitized_detail=(
                            f"Requested allocation {requested_vnd} VND exceeds evidence "
                            f"'{ev_id}' cap {int(ev_bound)} VND."
                        ),
                        evidence_ids=[ev_id],
                    )
                )
                continue

            verified_allocation_evidence_count += 1

        elif write_tool == WriteToolName.UPDATE_PAYMENT_STATUS:
            target_order = str(action.args["order_id"])
            target_status = str(action.args["status"])
            linked_payments = (linked_payments_by_order or {}).get(target_order, set())
            matches_order = ev_order_id == target_order or (
                ev_order_id is None and ev_payment_id in linked_payments
            )
            if not matches_order:
                violations.append(
                    Violation(
                        code=ViolationCode.PROVENANCE_VIOLATION,
                        stage=ViolationStage.PROVENANCE,
                        action_id=action.action_id,
                        rule_id="EVIDENCE_STATUS_TARGET_MATCH",
                        resource_keys=[f"evidence:{ev_id}", f"order:{target_order}"],
                        repairable=True,
                        allowed_repair_ops=[EditOp.REPLACE, EditOp.REMOVE],
                        sanitized_detail=(
                            f"Evidence '{ev_id}' does not target order '{target_order}'."
                        ),
                        evidence_ids=[ev_id],
                    )
                )
                continue

            if target_status == OrderPaymentStatus.PAID.value and (
                relation == EvidenceRelation.AMOUNT_DATE_HEURISTIC.value
                or eligibility not in _ALLOCATION_ELIGIBLE_STATES
            ):
                violations.append(
                    Violation(
                        code=ViolationCode.INELIGIBLE_EVIDENCE,
                        stage=ViolationStage.PROVENANCE,
                        action_id=action.action_id,
                        rule_id="EVIDENCE_PAID_REQUIRES_VERIFIED",
                        resource_keys=[f"evidence:{ev_id}", f"order:{target_order}"],
                        repairable=True,
                        allowed_repair_ops=[EditOp.REPLACE, EditOp.DEFER, EditOp.REMOVE],
                        sanitized_detail=(
                            f"Cannot mark order '{target_order}' Paid using unverified or "
                            f"heuristic evidence '{ev_id}'."
                        ),
                        evidence_ids=[ev_id],
                    )
                )
                continue

        elif write_tool == WriteToolName.LINK_SOURCE_RECORD:
            target_payment = str(action.args["payment_id"])
            target_source_rec = str(action.args["source_record_id"])
            if ev_payment_id is not None and ev_payment_id != target_payment:
                violations.append(
                    Violation(
                        code=ViolationCode.PROVENANCE_VIOLATION,
                        stage=ViolationStage.PROVENANCE,
                        action_id=action.action_id,
                        rule_id="EVIDENCE_LINK_PAYMENT_MATCH",
                        resource_keys=[f"evidence:{ev_id}", f"payment:{target_payment}"],
                        repairable=True,
                        allowed_repair_ops=[EditOp.REPLACE, EditOp.REMOVE],
                        sanitized_detail=(
                            f"Evidence '{ev_id}' references a different payment than "
                            f"'{target_payment}'."
                        ),
                        evidence_ids=[ev_id],
                    )
                )
                continue
            if ev_payment_id is None and str(row["source_record_id"]) != target_source_rec:
                violations.append(
                    Violation(
                        code=ViolationCode.PROVENANCE_VIOLATION,
                        stage=ViolationStage.PROVENANCE,
                        action_id=action.action_id,
                        rule_id="EVIDENCE_LINK_SOURCE_MATCH",
                        resource_keys=[f"evidence:{ev_id}"],
                        repairable=True,
                        allowed_repair_ops=[EditOp.REPLACE, EditOp.REMOVE],
                        sanitized_detail=(
                            f"Evidence '{ev_id}' does not back source record '{target_source_rec}'."
                        ),
                        evidence_ids=[ev_id],
                    )
                )
                continue

        elif write_tool == WriteToolName.CREATE_REVIEW_CASE:
            req_order = action.args.get("order_id")
            req_payment = action.args.get("payment_id")
            matches_order = bool(req_order and ev_order_id == str(req_order))
            matches_payment = bool(req_payment and ev_payment_id == str(req_payment))
            if (ev_order_id is not None or ev_payment_id is not None) and not (
                matches_order or matches_payment
            ):
                violations.append(
                    Violation(
                        code=ViolationCode.PROVENANCE_VIOLATION,
                        stage=ViolationStage.PROVENANCE,
                        action_id=action.action_id,
                        rule_id="EVIDENCE_REVIEW_TARGET_MATCH",
                        resource_keys=[f"evidence:{ev_id}"],
                        repairable=True,
                        allowed_repair_ops=[EditOp.REPLACE, EditOp.REMOVE],
                        sanitized_detail=(
                            f"Evidence '{ev_id}' does not reference the review target."
                        ),
                        evidence_ids=[ev_id],
                    )
                )
                continue

    if (
        write_tool == WriteToolName.ALLOCATE_PAYMENT
        and verified_allocation_evidence_count == 0
        and not violations
    ):
        violations.append(
            Violation(
                code=ViolationCode.INELIGIBLE_EVIDENCE,
                stage=ViolationStage.PROVENANCE,
                action_id=action.action_id,
                rule_id="EVIDENCE_ALLOCATION_REQUIRED",
                repairable=True,
                allowed_repair_ops=[EditOp.REPLACE, EditOp.DEFER, EditOp.REMOVE],
                sanitized_detail=(
                    "allocate_payment requires at least one verified eligible evidence item."
                ),
                evidence_ids=list(action.evidence_ids),
            )
        )

    return violations
