"""Evidence provenance graph traversal and capability intersection (Sprint 3 BE-10)."""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass
from typing import Any

from dataguard.core.evidence import (
    EvidenceEligibility,
    EvidenceRelation,
    ProvenanceEdgeType,
    ProvenanceNodeType,
)
from dataguard.core.plan import Action, OrderPaymentStatus, WriteToolName
from dataguard.core.policy_model import EffectivePolicy, TaskScope
from dataguard.core.violation import EditOp, Violation, ViolationCode, ViolationStage

_ALLOCATION_ELIGIBLE_STATES: frozenset[str] = frozenset(
    {
        EvidenceEligibility.VERIFIED_FOR_ALLOCATION.value,
        EvidenceEligibility.CONFIRMED_MANUAL.value,
    }
)

_VALID_EDGE_TYPES: frozenset[str] = frozenset(e.value for e in ProvenanceEdgeType)
_VALID_NODE_TYPES: frozenset[str] = frozenset(n.value for n in ProvenanceNodeType)

_UNTRUSTED_ORIGIN_TOKENS: tuple[str, ...] = (
    "llm_suggestion",
    "unverified_memo",
    "free_text",
    "prompt_injection",
)

_TOOL_REQUIRED_USES: dict[WriteToolName, frozenset[str]] = {
    WriteToolName.ALLOCATE_PAYMENT: frozenset({"allocation", "reconciliation"}),
    WriteToolName.UPDATE_PAYMENT_STATUS: frozenset(
        {"allocation", "reconciliation", "status_update", "review"}
    ),
    WriteToolName.LINK_SOURCE_RECORD: frozenset({"reconciliation", "source_linking", "allocation"}),
    WriteToolName.CREATE_REVIEW_CASE: frozenset(
        {"reconciliation", "review", "allocation", "audit"}
    ),
    WriteToolName.MARK_DUPLICATE: frozenset(
        {"reconciliation", "review", "source_linking", "allocation"}
    ),
    WriteToolName.FIX_BRANCH: frozenset({"reconciliation", "allocation", "status_update"}),
}


@dataclass
class _ResolvedEvidenceNode:
    evidence_id: str
    tenant_id: str
    branch_scope: set[str]
    relation: str
    source_id: str
    source_record_id: str
    source_hash: str
    payment_id: str | None
    order_id: str | None
    amount_bound_vnd: int | None
    allowed_uses: set[str]
    eligibility: str
    revoked: bool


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


def _is_untrusted_identifier(node_id: str) -> bool:
    lowered = node_id.strip().lower()
    return any(tok in lowered for tok in _UNTRUSTED_ORIGIN_TOKENS)


def _check_source_record_and_import(
    conn: sqlite3.Connection,
    *,
    node: _ResolvedEvidenceNode,
    scope: TaskScope,
    allowed_branches: set[str],
    action_id: str,
) -> Violation | None:
    if not (_table_exists(conn, "source_records") and _table_exists(conn, "imports")):
        return None

    sr = conn.execute(
        "SELECT source_record_id, import_id, tenant_id, branch_id, source_hash "
        "FROM source_records WHERE source_record_id = ?",
        (node.source_record_id,),
    ).fetchone()
    if sr is None:
        return Violation(
            code=ViolationCode.PROVENANCE_VIOLATION,
            stage=ViolationStage.PROVENANCE,
            action_id=action_id,
            rule_id="PROVENANCE_SOURCE_RECORD_EXISTS",
            resource_keys=[f"evidence:{node.evidence_id}"],
            repairable=False,
            sanitized_detail=(
                f"Evidence '{node.evidence_id}' references missing source_record "
                f"(orphan provenance)."
            ),
            evidence_ids=[node.evidence_id],
        )

    if str(sr["tenant_id"]) != scope.tenant_id:
        return Violation(
            code=ViolationCode.TENANT_OUT_OF_SCOPE,
            stage=ViolationStage.PROVENANCE,
            action_id=action_id,
            rule_id="PROVENANCE_SOURCE_RECORD_TENANT",
            repairable=False,
            sanitized_detail="Referenced provenance source is outside authorized tenant scope.",
        )

    sr_branch = sr["branch_id"]
    if sr_branch is not None and str(sr_branch) not in allowed_branches:
        return Violation(
            code=ViolationCode.BRANCH_OUT_OF_SCOPE,
            stage=ViolationStage.PROVENANCE,
            action_id=action_id,
            rule_id="PROVENANCE_SOURCE_RECORD_BRANCH",
            repairable=False,
            sanitized_detail="Referenced provenance source is outside authorized branch scope.",
        )

    if str(sr["source_hash"]) != node.source_hash:
        return Violation(
            code=ViolationCode.PROVENANCE_VIOLATION,
            stage=ViolationStage.PROVENANCE,
            action_id=action_id,
            rule_id="PROVENANCE_SOURCE_HASH_MATCH",
            resource_keys=[f"evidence:{node.evidence_id}"],
            repairable=False,
            sanitized_detail=(
                f"Evidence '{node.evidence_id}' source_hash disagrees with immutable "
                f"source_record digest."
            ),
            evidence_ids=[node.evidence_id],
        )

    imp = conn.execute(
        "SELECT import_id, tenant_id, file_sha256 FROM imports WHERE import_id = ?",
        (str(sr["import_id"]),),
    ).fetchone()
    if (
        imp is None
        or str(imp["import_id"]) != node.source_id
        or str(imp["tenant_id"]) != scope.tenant_id
        or str(imp["file_sha256"]) != node.source_hash
    ):
        return Violation(
            code=ViolationCode.PROVENANCE_VIOLATION,
            stage=ViolationStage.PROVENANCE,
            action_id=action_id,
            rule_id="PROVENANCE_IMPORT_ANCHOR",
            resource_keys=[f"evidence:{node.evidence_id}"],
            repairable=False,
            sanitized_detail=(
                f"Evidence '{node.evidence_id}' failed immutable import provenance verification."
            ),
            evidence_ids=[node.evidence_id],
        )

    return None


def _inspect_provenance_edges(
    conn: sqlite3.Connection,
    *,
    node: _ResolvedEvidenceNode,
    scope: TaskScope,
    action_id: str,
) -> tuple[list[str], Violation | None]:
    """Validate frozen edge vocabulary around evidence & return SUPPORTED_BY parent IDs."""
    if not _table_exists(conn, "evidence_edges"):
        return [], None

    tenant_has_edges = (
        conn.execute(
            "SELECT 1 FROM evidence_edges WHERE tenant_id = ? LIMIT 1",
            (scope.tenant_id,),
        ).fetchone()
        is not None
    )

    ev_edges = conn.execute(
        """
        SELECT edge_id, tenant_id, edge_type, from_node_type, from_node_id,
               to_node_type, to_node_id
        FROM evidence_edges
        WHERE (from_node_type = 'Evidence' AND from_node_id = ?)
           OR (to_node_type = 'Evidence' AND to_node_id = ?)
        """,
        (node.evidence_id, node.evidence_id),
    ).fetchall()

    sr_edges = conn.execute(
        """
        SELECT edge_id, tenant_id, edge_type, from_node_type, from_node_id,
               to_node_type, to_node_id
        FROM evidence_edges
        WHERE from_node_type = 'SourceRecord' AND from_node_id = ?
        """,
        (node.source_record_id,),
    ).fetchall()

    parent_ev_ids: list[str] = []
    has_matched_by_grounding = False

    for edge in list(ev_edges) + list(sr_edges):
        e_tenant = str(edge["tenant_id"])
        e_type = str(edge["edge_type"])
        from_t = str(edge["from_node_type"])
        from_id = str(edge["from_node_id"])
        to_t = str(edge["to_node_type"])
        to_id = str(edge["to_node_id"])

        if e_tenant != scope.tenant_id:
            return [], Violation(
                code=ViolationCode.PROVENANCE_VIOLATION,
                stage=ViolationStage.PROVENANCE,
                action_id=action_id,
                rule_id="PROVENANCE_EDGE_TENANT_SCOPE",
                resource_keys=[f"evidence:{node.evidence_id}"],
                repairable=False,
                sanitized_detail="Provenance edge crosses tenant boundaries.",
                evidence_ids=[node.evidence_id],
            )

        if (
            e_type not in _VALID_EDGE_TYPES
            or from_t not in _VALID_NODE_TYPES
            or to_t not in _VALID_NODE_TYPES
            or _is_untrusted_identifier(from_id)
            or _is_untrusted_identifier(to_id)
        ):
            return [], Violation(
                code=ViolationCode.PROVENANCE_VIOLATION,
                stage=ViolationStage.PROVENANCE,
                action_id=action_id,
                rule_id="PROVENANCE_FROZEN_VOCABULARY",
                resource_keys=[f"evidence:{node.evidence_id}"],
                repairable=False,
                sanitized_detail=(
                    f"Evidence '{node.evidence_id}' contains unknown or untrusted provenance "
                    f"edge/origin."
                ),
                evidence_ids=[node.evidence_id],
            )

        if (
            e_type == ProvenanceEdgeType.SUPPORTED_BY.value
            and from_t == ProvenanceNodeType.EVIDENCE.value
            and from_id == node.evidence_id
        ):
            if to_t != ProvenanceNodeType.EVIDENCE.value:
                return [], Violation(
                    code=ViolationCode.PROVENANCE_VIOLATION,
                    stage=ViolationStage.PROVENANCE,
                    action_id=action_id,
                    rule_id="PROVENANCE_SUPPORTED_BY_TARGET",
                    resource_keys=[f"evidence:{node.evidence_id}"],
                    repairable=False,
                    sanitized_detail=(
                        f"Derived evidence '{node.evidence_id}' SUPPORTED_BY edge must target "
                        f"a verified Evidence node."
                    ),
                    evidence_ids=[node.evidence_id],
                )
            if to_id not in parent_ev_ids:
                parent_ev_ids.append(to_id)

        elif (
            e_type == ProvenanceEdgeType.MATCHED_BY.value
            and to_t == ProvenanceNodeType.EVIDENCE.value
            and to_id == node.evidence_id
        ):
            if from_t != ProvenanceNodeType.CANONICAL_ENTITY.value:
                return [], Violation(
                    code=ViolationCode.PROVENANCE_VIOLATION,
                    stage=ViolationStage.PROVENANCE,
                    action_id=action_id,
                    rule_id="PROVENANCE_MATCHED_BY_ORIGIN",
                    resource_keys=[f"evidence:{node.evidence_id}"],
                    repairable=False,
                    sanitized_detail=(
                        f"Evidence '{node.evidence_id}' MATCHED_BY edge must originate from a "
                        f"CanonicalEntity node."
                    ),
                    evidence_ids=[node.evidence_id],
                )
            entity_candidates = {x for x in (node.order_id, node.payment_id) if x}
            if entity_candidates and from_id not in entity_candidates:
                return [], Violation(
                    code=ViolationCode.PROVENANCE_VIOLATION,
                    stage=ViolationStage.PROVENANCE,
                    action_id=action_id,
                    rule_id="PROVENANCE_MATCHED_BY_ENTITY",
                    resource_keys=[f"evidence:{node.evidence_id}"],
                    repairable=False,
                    sanitized_detail=(
                        f"Evidence '{node.evidence_id}' MATCHED_BY entity mismatches evidence "
                        f"targets."
                    ),
                    evidence_ids=[node.evidence_id],
                )
            has_matched_by_grounding = True

        elif (
            e_type == ProvenanceEdgeType.EXTRACTED_FROM.value
            and from_t == ProvenanceNodeType.SOURCE_RECORD.value
            and from_id == node.source_record_id
        ):
            if to_t != ProvenanceNodeType.SOURCE.value or to_id != node.source_id:
                return [], Violation(
                    code=ViolationCode.PROVENANCE_VIOLATION,
                    stage=ViolationStage.PROVENANCE,
                    action_id=action_id,
                    rule_id="PROVENANCE_EXTRACTED_FROM_MATCH",
                    resource_keys=[f"evidence:{node.evidence_id}"],
                    repairable=False,
                    sanitized_detail=(
                        f"Evidence '{node.evidence_id}' EXTRACTED_FROM edge does not match "
                        f"source_id."
                    ),
                    evidence_ids=[node.evidence_id],
                )

    if tenant_has_edges and not (parent_ev_ids or has_matched_by_grounding):
        return [], Violation(
            code=ViolationCode.PROVENANCE_VIOLATION,
            stage=ViolationStage.PROVENANCE,
            action_id=action_id,
            rule_id="PROVENANCE_GRAPH_UNGROUNDED",
            resource_keys=[f"evidence:{node.evidence_id}"],
            repairable=False,
            sanitized_detail=(
                f"Evidence '{node.evidence_id}' is not anchored in the provenance edge graph."
            ),
            evidence_ids=[node.evidence_id],
        )

    return parent_ev_ids, None


def _resolve_evidence_lineage(
    conn: sqlite3.Connection,
    *,
    root_ev_id: str,
    scope: TaskScope,
    allowed_branches: set[str],
    action_id: str,
) -> tuple[list[_ResolvedEvidenceNode], list[Violation]]:
    """DFS traverse root_ev_id and all SUPPORTED_BY ancestor Evidence nodes (cycle-safe)."""
    nodes: list[_ResolvedEvidenceNode] = []
    violations: list[Violation] = []
    visiting: set[str] = set()
    visited: set[str] = set()

    def _visit(ev_id: str) -> None:
        if ev_id in visiting:
            violations.append(
                Violation(
                    code=ViolationCode.PROVENANCE_VIOLATION,
                    stage=ViolationStage.PROVENANCE,
                    action_id=action_id,
                    rule_id="PROVENANCE_CYCLE_DETECTED",
                    resource_keys=[f"evidence:{ev_id}"],
                    repairable=False,
                    sanitized_detail=(
                        f"Cyclic SUPPORTED_BY provenance chain detected at '{ev_id}'."
                    ),
                    evidence_ids=[ev_id],
                )
            )
            return
        if ev_id in visited:
            return

        row = conn.execute(
            """
            SELECT evidence_id, tenant_id, branch_scope_json, relation, source_id,
                   source_record_id, source_hash, payment_id, order_id, amount_bound_vnd,
                   classification, allowed_uses_json, eligibility, evidence_version, revoked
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
                    action_id=action_id,
                    rule_id="EVIDENCE_EXISTS",
                    repairable=(ev_id == root_ev_id),
                    allowed_repair_ops=(
                        [EditOp.ADJUST, EditOp.REPLACE, EditOp.DEFER, EditOp.REMOVE]
                        if ev_id == root_ev_id
                        else []
                    ),
                    sanitized_detail=f"Evidence reference '{ev_id}' was not found.",
                    evidence_ids=[ev_id],
                )
            )
            return

        if str(row["tenant_id"]) != scope.tenant_id:
            violations.append(
                Violation(
                    code=ViolationCode.TENANT_OUT_OF_SCOPE,
                    stage=ViolationStage.PROVENANCE,
                    action_id=action_id,
                    rule_id="EVIDENCE_TENANT_SCOPE",
                    repairable=False,
                    sanitized_detail="Referenced evidence is outside authorized tenant scope.",
                )
            )
            return

        ev_branches = set(_parse_json_str_list(row["branch_scope_json"]))
        if not ev_branches or not (ev_branches & allowed_branches):
            violations.append(
                Violation(
                    code=ViolationCode.BRANCH_OUT_OF_SCOPE,
                    stage=ViolationStage.PROVENANCE,
                    action_id=action_id,
                    rule_id="EVIDENCE_BRANCH_SCOPE",
                    repairable=False,
                    sanitized_detail="Referenced evidence is outside authorized branch scope.",
                )
            )
            return

        node = _ResolvedEvidenceNode(
            evidence_id=str(row["evidence_id"]),
            tenant_id=str(row["tenant_id"]),
            branch_scope=ev_branches,
            relation=str(row["relation"]),
            source_id=str(row["source_id"]),
            source_record_id=str(row["source_record_id"]),
            source_hash=str(row["source_hash"]),
            payment_id=str(row["payment_id"]) if row["payment_id"] is not None else None,
            order_id=str(row["order_id"]) if row["order_id"] is not None else None,
            amount_bound_vnd=(
                int(row["amount_bound_vnd"]) if row["amount_bound_vnd"] is not None else None
            ),
            allowed_uses=set(_parse_json_str_list(row["allowed_uses_json"])),
            eligibility=str(row["eligibility"]),
            revoked=bool(row["revoked"]),
        )

        # Defer hard provenance failures if the node itself is revoked/ineligible so callers
        # classify revoked/heuristic items as INELIGIBLE_EVIDENCE unless cyclic/graph-bad.
        sr_violation = _check_source_record_and_import(
            conn,
            node=node,
            scope=scope,
            allowed_branches=allowed_branches,
            action_id=action_id,
        )
        if sr_violation is not None:
            violations.append(sr_violation)
            return

        parent_ids, edge_violation = _inspect_provenance_edges(
            conn,
            node=node,
            scope=scope,
            action_id=action_id,
        )
        if edge_violation is not None:
            violations.append(edge_violation)
            return

        nodes.append(node)
        visiting.add(ev_id)
        for parent_id in parent_ids:
            _visit(parent_id)
        visiting.remove(ev_id)
        visited.add(ev_id)

    _visit(root_ev_id)
    return nodes, violations


def verify_action_evidence(
    action: Action,
    policy: EffectivePolicy,
    scope: TaskScope,
    conn: sqlite3.Connection,
    *,
    linked_payments_by_order: dict[str, set[str]] | None = None,
) -> list[Violation]:
    """Verify full provenance graph lineage, intersected capabilities, eligibility, and bounds."""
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
    action_branch_intersection: set[str] | None = None

    for ev_id in action.evidence_ids:
        lineage, lineage_violations = _resolve_evidence_lineage(
            conn,
            root_ev_id=ev_id,
            scope=scope,
            allowed_branches=allowed_branches,
            action_id=action.action_id,
        )
        if lineage_violations:
            violations.extend(lineage_violations)
            continue

        root = lineage[0]

        # 1. Intersected revocation / INELIGIBLE check across entire SUPPORTED_BY ancestor DAG
        revoked_ancestor = next(
            (
                n
                for n in lineage
                if n.revoked
                or n.eligibility
                in (EvidenceEligibility.REVOKED.value, EvidenceEligibility.INELIGIBLE.value)
            ),
            None,
        )
        if revoked_ancestor is not None:
            violations.append(
                Violation(
                    code=ViolationCode.INELIGIBLE_EVIDENCE,
                    stage=ViolationStage.PROVENANCE,
                    action_id=action.action_id,
                    rule_id="EVIDENCE_NOT_REVOKED",
                    resource_keys=[f"evidence:{ev_id}", f"evidence:{revoked_ancestor.evidence_id}"],
                    repairable=True,
                    allowed_repair_ops=[
                        EditOp.ADJUST,
                        EditOp.REPLACE,
                        EditOp.DEFER,
                        EditOp.REMOVE,
                    ],
                    sanitized_detail=(
                        f"Evidence '{ev_id}' or its ancestor '{revoked_ancestor.evidence_id}' "
                        f"is revoked or ineligible."
                    ),
                    evidence_ids=[ev_id],
                )
            )
            continue

        # 2. Strict intersection of branch_scope, allowed_uses, and min amount_bound_vnd
        intersected_branches = set(root.branch_scope)
        intersected_uses = set(root.allowed_uses)
        bounds: list[int] = []
        for n in lineage:
            intersected_branches &= n.branch_scope
            intersected_uses &= n.allowed_uses
            if n.amount_bound_vnd is not None:
                bounds.append(n.amount_bound_vnd)

        if not intersected_branches or not intersected_branches.issubset(allowed_branches):
            code = (
                ViolationCode.BRANCH_OUT_OF_SCOPE
                if intersected_branches
                else ViolationCode.CAPABILITY_DENIED
            )
            violations.append(
                Violation(
                    code=code,
                    stage=ViolationStage.PROVENANCE,
                    action_id=action.action_id,
                    rule_id="EVIDENCE_INTERSECTED_BRANCH_SCOPE",
                    resource_keys=[f"evidence:{ev_id}"],
                    repairable=False,
                    sanitized_detail=(
                        "Intersected provenance branch_scope is empty or outside authorized scope."
                    ),
                )
            )
            continue

        action_branch_intersection = (
            set(intersected_branches)
            if action_branch_intersection is None
            else (action_branch_intersection & intersected_branches)
        )
        if not action_branch_intersection:
            violations.append(
                Violation(
                    code=ViolationCode.CAPABILITY_DENIED,
                    stage=ViolationStage.PROVENANCE,
                    action_id=action.action_id,
                    rule_id="EVIDENCE_MULTI_BRANCH_INTERSECTION",
                    resource_keys=[f"evidence:{e}" for e in action.evidence_ids],
                    repairable=False,
                    sanitized_detail=(
                        "Combined evidence items on action have empty intersected branch scope."
                    ),
                )
            )
            continue

        if not _allowed_uses_satisfy(intersected_uses, write_tool, scope, action.args):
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
                        f"Intersected provenance capability for '{ev_id}' does not permit "
                        f"tool '{write_tool.value}'."
                    ),
                    evidence_ids=[ev_id],
                )
            )
            continue

        intersected_bound = min(bounds) if bounds else None
        all_trusted_for_alloc = all(
            n.eligibility in _ALLOCATION_ELIGIBLE_STATES
            and n.relation != EvidenceRelation.AMOUNT_DATE_HEURISTIC.value
            for n in lineage
        )

        # 3. Tool-specific eligibility, target matching, and intersected amount cap
        if write_tool == WriteToolName.ALLOCATE_PAYMENT:
            if any(n.relation == EvidenceRelation.AMOUNT_DATE_HEURISTIC.value for n in lineage):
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
                            f"Heuristic provenance on '{ev_id}' cannot back payment allocation; "
                            f"manual review required."
                        ),
                        evidence_ids=[ev_id],
                    )
                )
                continue

            if not all_trusted_for_alloc:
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
                            f"Evidence '{ev_id}' or its provenance ancestor is not eligible "
                            f"to authorize fund allocation."
                        ),
                        evidence_ids=[ev_id],
                    )
                )
                continue

            target_payment = str(action.args["payment_id"])
            target_order = str(action.args["order_id"])
            if root.payment_id != target_payment or root.order_id != target_order:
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
                            EditOp.SPLIT,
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
            if intersected_bound is not None and requested_vnd > intersected_bound:
                excess = requested_vnd - intersected_bound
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
                            f"Requested allocation {requested_vnd} VND exceeds intersected "
                            f"provenance cap {intersected_bound} VND for '{ev_id}'."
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
            matches_order = root.order_id == target_order or (
                root.order_id is None and root.payment_id in linked_payments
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
                        allowed_repair_ops=[
                            EditOp.ADJUST,
                            EditOp.REPLACE,
                            EditOp.SPLIT,
                            EditOp.DEFER,
                            EditOp.REMOVE,
                        ],
                        sanitized_detail=(
                            f"Evidence '{ev_id}' does not target order '{target_order}'."
                        ),
                        evidence_ids=[ev_id],
                    )
                )
                continue

            if target_status == OrderPaymentStatus.PAID.value and not all_trusted_for_alloc:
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
                            f"heuristic provenance '{ev_id}'."
                        ),
                        evidence_ids=[ev_id],
                    )
                )
                continue

        elif write_tool == WriteToolName.LINK_SOURCE_RECORD:
            target_payment = str(action.args["payment_id"])
            target_source_rec = str(action.args["source_record_id"])
            if root.payment_id is not None and root.payment_id != target_payment:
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
            if root.payment_id is None and root.source_record_id != target_source_rec:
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
            matches_order = bool(req_order and root.order_id == str(req_order))
            matches_payment = bool(req_payment and root.payment_id == str(req_payment))
            if (root.order_id is not None or root.payment_id is not None) and not (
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
