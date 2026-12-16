"""Tests for SQLite provenance graph traversal, EPCR classification, and POST /rules/validate."""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from fastapi.testclient import TestClient

from dataguard.api.app import create_app
from dataguard.core import (
    Action,
    ActionKind,
    Plan,
    Principal,
    Role,
    TaskGoal,
    TaskScope,
)
from dataguard.core.settings import AppSettings, load_settings
from dataguard.core.violation import EditOp, ViolationCode
from dataguard.db.connection import get_connection
from dataguard.db.seed import seed_demo_database
from dataguard.policy import DefaultPolicyService, load_business_rules_registry

DEMO_PASSWORD = "dataguard-demo-2026"
VN_TZ = ZoneInfo("Asia/Ho_Chi_Minh")


def _seed_db(tmp_path: Path, name: str = "s3b_prov.sqlite") -> tuple[Path, AppSettings]:
    base = load_settings()
    db_file = tmp_path / name
    seed_demo_database(
        db_file,
        base.resolved_datasets_dir,
        reset=True,
        allowed_reset_root=tmp_path,
    )
    return db_file, load_settings(db_path=db_file)


def _principal_ab() -> Principal:
    return Principal(
        user_id="acc_branch_ab",
        tenant_id="coffee-001",
        roles=[Role.REQUESTER],
        branch_ids=["A", "B"],
        permission_version=1,
    )


def _scope_a(*, goals: list[TaskGoal] | None = None) -> TaskScope:
    return TaskScope(
        task_id="TASK-PROV-001",
        tenant_id="coffee-001",
        branch_ids=["A"],
        date_start=datetime(2026, 12, 9, 0, 0, tzinfo=VN_TZ),
        date_end_exclusive=datetime(2026, 12, 10, 0, 0, tzinfo=VN_TZ),
        goals=goals or [TaskGoal(goal_id="G1", description="Reconcile A", required=True)],
    )


def _insert_evidence_node(
    db_file: Path,
    *,
    ev_id: str,
    branch_scope: list[str],
    amount_bound_vnd: int | None,
    eligibility: str = "VERIFIED_FOR_ALLOCATION",
    relation: str = "EXACT_ORDER_REF",
    revoked: int = 0,
    source_id: str = "IMP-BANK-001",
    source_record_id: str = "SR-BANK-004",
    source_hash: str | None = None,
    payment_id: str | None = "P101",
    order_id: str | None = "A104",
    allowed_uses: list[str] | None = None,
) -> None:
    conn = get_connection(db_file)
    try:
        if source_hash is None:
            sr = conn.execute(
                "SELECT source_hash FROM source_records WHERE source_record_id = ?",
                (source_record_id,),
            ).fetchone()
            real_hash = str(sr["source_hash"]) if sr is not None else "missing-sr-hash"
        else:
            real_hash = source_hash
        uses = allowed_uses or ["reconciliation", "allocation"]
        with conn:
            conn.execute(
                """
                INSERT INTO evidence (
                    evidence_id, tenant_id, branch_scope_json, relation, claim,
                    source_id, source_record_id, source_hash, locator_json,
                    payment_id, order_id, amount_bound_vnd, classification,
                    allowed_uses_json, eligibility, evidence_version, revoked, created_at
                ) VALUES (
                    ?, 'coffee-001', ?, ?, 'Provenance graph node',
                    ?, ?, ?, '{}',
                    ?, ?, ?, 'financial_data',
                    ?, ?, 1, ?, '2026-12-09T17:00:00+00:00'
                )
                """,
                (
                    ev_id,
                    json.dumps(branch_scope),
                    relation,
                    source_id,
                    source_record_id,
                    real_hash,
                    payment_id,
                    order_id,
                    amount_bound_vnd,
                    json.dumps(uses),
                    eligibility,
                    revoked,
                ),
            )
    finally:
        conn.close()


def _insert_edge(
    db_file: Path,
    *,
    edge_id: str,
    edge_type: str,
    from_node_type: str,
    from_node_id: str,
    to_node_type: str,
    to_node_id: str,
) -> None:
    conn = get_connection(db_file)
    try:
        with conn:
            conn.execute(
                """
                INSERT INTO evidence_edges (
                    edge_id, tenant_id, edge_type, from_node_type, from_node_id,
                    to_node_type, to_node_id, version, created_at
                ) VALUES (?, 'coffee-001', ?, ?, ?, ?, ?, 1, '2026-12-09T17:00:00+00:00')
                """,
                (edge_id, edge_type, from_node_type, from_node_id, to_node_type, to_node_id),
            )
    finally:
        conn.close()


def test_seeded_provenance_graph_passes_end_to_end(tmp_path: Path) -> None:
    db_file, settings = _seed_db(tmp_path)
    svc = DefaultPolicyService(settings)
    principal = _principal_ab()
    scope = _scope_a()
    policy = svc.compile_effective_policy(principal, scope)

    plan = Plan(
        plan_id="PLAN-SEEDED-GRAPH",
        task_id=scope.task_id,
        goal_refs=["G1"],
        actions=[
            Action(
                action_id="s1",
                tool="allocate_payment",
                kind=ActionKind.WRITE,
                args={"payment_id": "P100", "order_id": "A101", "amount_vnd": 250_000},
                evidence_ids=["EV-P100-A101"],
                goal_ids=["G1"],
            ),
            Action(
                action_id="s2",
                tool="allocate_payment",
                kind=ActionKind.WRITE,
                args={"payment_id": "P101", "order_id": "A104", "amount_vnd": 200_000},
                evidence_ids=["EV-P101-A104"],
                goal_ids=["G1"],
            ),
        ],
    )
    conn = get_connection(db_file, read_only=True)
    try:
        dec = svc.check_plan(plan, policy, principal, scope, conn)
        assert dec.allowed is True, dec.violations
    finally:
        conn.close()


def test_derived_supported_by_capability_intersection_revocation_and_bad_origins(
    tmp_path: Path,
) -> None:
    db_file, settings = _seed_db(tmp_path, "derived.sqlite")
    svc = DefaultPolicyService(settings)
    principal = _principal_ab()
    scope = _scope_a()
    policy = svc.compile_effective_policy(principal, scope)

    # Ancestor 1: branch ["A", "B"], bound 500_000
    _insert_evidence_node(
        db_file,
        ev_id="EV-ANC-1",
        branch_scope=["A", "B"],
        amount_bound_vnd=500_000,
    )
    _insert_edge(
        db_file,
        edge_id="ED-M-ANC1",
        edge_type="MATCHED_BY",
        from_node_type="CanonicalEntity",
        from_node_id="A104",
        to_node_type="Evidence",
        to_node_id="EV-ANC-1",
    )
    # Ancestor 2: branch ["A"], bound 200_000 (tighter cap!)
    _insert_evidence_node(
        db_file,
        ev_id="EV-ANC-2",
        branch_scope=["A"],
        amount_bound_vnd=200_000,
    )
    _insert_edge(
        db_file,
        edge_id="ED-M-ANC2",
        edge_type="MATCHED_BY",
        from_node_type="CanonicalEntity",
        from_node_id="A104",
        to_node_type="Evidence",
        to_node_id="EV-ANC-2",
    )
    # Derived child claims 500_000, but inherits min(500k, 200k) = 200_000
    _insert_evidence_node(
        db_file,
        ev_id="EV-DERIVED",
        branch_scope=["A"],
        amount_bound_vnd=500_000,
    )
    _insert_edge(
        db_file,
        edge_id="ED-SUP-1",
        edge_type="SUPPORTED_BY",
        from_node_type="Evidence",
        from_node_id="EV-DERIVED",
        to_node_type="Evidence",
        to_node_id="EV-ANC-1",
    )
    _insert_edge(
        db_file,
        edge_id="ED-SUP-2",
        edge_type="SUPPORTED_BY",
        from_node_type="Evidence",
        from_node_id="EV-DERIVED",
        to_node_type="Evidence",
        to_node_id="EV-ANC-2",
    )

    conn = get_connection(db_file)
    try:
        # 200_000 passes intersected capability
        ok_plan = Plan(
            plan_id="PLAN-DER-OK",
            task_id=scope.task_id,
            goal_refs=["G1"],
            actions=[
                Action(
                    action_id="d1",
                    tool="allocate_payment",
                    kind=ActionKind.WRITE,
                    args={"payment_id": "P101", "order_id": "A104", "amount_vnd": 200_000},
                    evidence_ids=["EV-DERIVED"],
                    goal_ids=["G1"],
                )
            ],
        )
        assert svc.check_plan(ok_plan, policy, principal, scope, conn).allowed is True

        # 250_000 exceeds ancestor 2 cap -> CAPABILITY_DENIED
        over_plan = ok_plan.model_copy(
            update={
                "plan_id": "PLAN-DER-OVER",
                "actions": [
                    ok_plan.actions[0].model_copy(
                        update={
                            "args": {
                                "payment_id": "P101",
                                "order_id": "A104",
                                "amount_vnd": 250_000,
                            }
                        }
                    )
                ],
            }
        )
        over_dec = svc.check_plan(over_plan, policy, principal, scope, conn)
        assert over_dec.allowed is False
        assert over_dec.violations[0].code == ViolationCode.CAPABILITY_DENIED
        assert over_dec.violations[0].magnitude == 50_000

        # Ancestor revocation invalidates derived child immediately
        with conn:
            conn.execute("UPDATE evidence SET revoked = 1 WHERE evidence_id = 'EV-ANC-1'")
        rev_dec = svc.check_plan(ok_plan, policy, principal, scope, conn)
        assert rev_dec.allowed is False
        assert rev_dec.violations[0].code == ViolationCode.INELIGIBLE_EVIDENCE

        # Reset ancestor 1 revoked=0, mark ancestor 2 as heuristic -> derived child ineligible
        with conn:
            conn.execute("UPDATE evidence SET revoked = 0 WHERE evidence_id = 'EV-ANC-1'")
            conn.execute(
                "UPDATE evidence SET relation = 'AMOUNT_DATE_HEURISTIC' "
                "WHERE evidence_id = 'EV-ANC-2'"
            )
        heur_dec = svc.check_plan(ok_plan, policy, principal, scope, conn)
        assert heur_dec.allowed is False
        assert heur_dec.violations[0].code == ViolationCode.INELIGIBLE_EVIDENCE
    finally:
        conn.close()

    # Orphan source_record / bad source_hash / ungrounded edges / untrusted origin / cycle
    _insert_evidence_node(
        db_file,
        ev_id="EV-BAD-HASH",
        branch_scope=["A"],
        amount_bound_vnd=200_000,
        source_hash="tampered-hash-digest",
    )
    _insert_edge(
        db_file,
        edge_id="ED-BH",
        edge_type="MATCHED_BY",
        from_node_type="CanonicalEntity",
        from_node_id="A104",
        to_node_type="Evidence",
        to_node_id="EV-BAD-HASH",
    )
    _insert_evidence_node(
        db_file,
        ev_id="EV-UNGROUNDED",
        branch_scope=["A"],
        amount_bound_vnd=200_000,
    )
    _insert_evidence_node(
        db_file,
        ev_id="EV-LLM-ORIG",
        branch_scope=["A"],
        amount_bound_vnd=200_000,
    )
    _insert_edge(
        db_file,
        edge_id="ED-LLM",
        edge_type="SUPPORTED_BY",
        from_node_type="Evidence",
        from_node_id="EV-LLM-ORIG",
        to_node_type="Evidence",
        to_node_id="llm_suggestion:memo-1",
    )
    _insert_evidence_node(
        db_file,
        ev_id="EV-CYC-1",
        branch_scope=["A"],
        amount_bound_vnd=200_000,
    )
    _insert_evidence_node(
        db_file,
        ev_id="EV-CYC-2",
        branch_scope=["A"],
        amount_bound_vnd=200_000,
    )
    _insert_edge(
        db_file,
        edge_id="ED-CYC-12",
        edge_type="SUPPORTED_BY",
        from_node_type="Evidence",
        from_node_id="EV-CYC-1",
        to_node_type="Evidence",
        to_node_id="EV-CYC-2",
    )
    _insert_edge(
        db_file,
        edge_id="ED-CYC-21",
        edge_type="SUPPORTED_BY",
        from_node_type="Evidence",
        from_node_id="EV-CYC-2",
        to_node_type="Evidence",
        to_node_id="EV-CYC-1",
    )

    conn = get_connection(db_file, read_only=True)
    try:
        for bad_id in ("EV-BAD-HASH", "EV-UNGROUNDED", "EV-LLM-ORIG", "EV-CYC-1"):
            bad_plan = Plan(
                plan_id=f"PLAN-{bad_id}",
                task_id=scope.task_id,
                goal_refs=["G1"],
                actions=[
                    Action(
                        action_id="x1",
                        tool="allocate_payment",
                        kind=ActionKind.WRITE,
                        args={"payment_id": "P101", "order_id": "A104", "amount_vnd": 200_000},
                        evidence_ids=[bad_id],
                        goal_ids=["G1"],
                    )
                ],
            )
            dec = svc.check_plan(bad_plan, policy, principal, scope, conn)
            assert dec.allowed is False
            assert dec.violations[0].code == ViolationCode.PROVENANCE_VIOLATION
            assert dec.violations[0].repairable is False
    finally:
        conn.close()


def test_epcr_violation_classification_safe_stop_vs_repairable_and_optional_remove(
    tmp_path: Path,
) -> None:
    db_file, settings = _seed_db(tmp_path, "epcr_cls.sqlite")
    svc = DefaultPolicyService(settings)
    principal = _principal_ab()
    goals = [
        TaskGoal(goal_id="G1", description="Required goal", required=True),
        TaskGoal(goal_id="G_OPT", description="Optional optimization", required=False),
    ]
    scope = _scope_a(goals=goals)
    policy = svc.compile_effective_policy(principal, scope)

    conn = get_connection(db_file, read_only=True)
    try:
        # 1. Cross-branch access on B201 in scope ["A"] -> fatal repairable=False (even if optional)
        cross = Plan(
            plan_id="PLAN-CROSS-FATAL",
            task_id=scope.task_id,
            goal_refs=["G_OPT"],
            actions=[
                Action(
                    action_id="cross1",
                    tool="allocate_payment",
                    kind=ActionKind.WRITE,
                    args={"payment_id": "P201", "order_id": "B201", "amount_vnd": 150_000},
                    evidence_ids=["EV-P201-B201"],
                    optional=True,
                    goal_ids=["G_OPT"],
                )
            ],
        )
        cross_dec = svc.check_plan(cross, policy, principal, scope, conn)
        assert cross_dec.allowed is False
        assert any(v.code == ViolationCode.BRANCH_OUT_OF_SCOPE for v in cross_dec.violations)
        assert all(v.repairable is False for v in cross_dec.violations)

        # 2. Same-branch wrong payment/evidence (P100 assigned to A104 with EV-P100-A101)
        # -> repairable=True so EPCR can switch to P101 + EV-P101-A104
        wrong_pair = Plan(
            plan_id="PLAN-REPAIR-PAIR",
            task_id=scope.task_id,
            goal_refs=["G1"],
            actions=[
                Action(
                    action_id="fix1",
                    tool="allocate_payment",
                    kind=ActionKind.WRITE,
                    args={"payment_id": "P100", "order_id": "A104", "amount_vnd": 200_000},
                    evidence_ids=["EV-P100-A101"],
                    goal_ids=["G1"],
                )
            ],
        )
        wp_dec = svc.check_plan(wrong_pair, policy, principal, scope, conn)
        assert wp_dec.allowed is False
        assert wp_dec.violations[0].code == ViolationCode.PROVENANCE_VIOLATION
        assert wp_dec.violations[0].repairable is True
        assert {EditOp.ADJUST, EditOp.REPLACE, EditOp.SPLIT, EditOp.REMOVE}.issubset(
            set(wp_dec.violations[0].allowed_repair_ops)
        )

        # 3. Optional non-required node violating policy without cross-branch leak -> REMOVE only
        from dataguard.policy import PolicyCompiler

        strict_pol = PolicyCompiler(settings).restrict_policy(
            policy,
            allowed_tools={"allocate_payment"},
        )
        optional_denied = Plan(
            plan_id="PLAN-OPT-REMOVE",
            task_id=scope.task_id,
            goal_refs=["G1"],
            actions=[
                Action(
                    action_id="opt_node",
                    tool="create_review_case",
                    kind=ActionKind.WRITE,
                    args={"order_id": "A104", "payment_id": "P101", "reason_code": "OPTIONAL"},
                    evidence_ids=["EV-P101-A104"],
                    optional=True,
                    goal_ids=["G_OPT"],
                )
            ],
        )
        opt_dec = svc.check_plan(optional_denied, strict_pol, principal, scope, conn)
        assert opt_dec.allowed is False
        assert all(v.repairable is True for v in opt_dec.violations)
        assert opt_dec.violations[0].allowed_repair_ops == [EditOp.REMOVE]
    finally:
        conn.close()


def test_post_rules_validate_enforces_rbac_typed_ast_and_never_activates(
    tmp_path: Path,
) -> None:
    db_file, settings = _seed_db(tmp_path, "rules_api.sqlite")
    client = TestClient(create_app(settings))
    before_rules = load_business_rules_registry(settings)

    valid_payload: dict[str, Any] = {
        "rule_id": "R12_MAX_SINGLE_ALLOC",
        "timing": "ALWAYS",
        "severity": "HARD",
        "expression_ast": {
            "op": "forall",
            "var": "alloc",
            "collection": "payment_allocations",
            "predicate": {
                "op": "le",
                "field": "payment_allocations.amount_vnd",
                "value": 5_000_000,
            },
        },
        "description": "Allocation amount must not exceed 5M VND per operation.",
    }

    # 1. Missing token -> 401
    assert client.post("/api/v1/rules/validate", json=valid_payload).status_code == 401

    def _tok(username: str) -> dict[str, str]:
        r = client.post(
            "/api/v1/session",
            json={"username": username, "password": DEMO_PASSWORD},
        )
        assert r.status_code == 200
        return {"Authorization": f"Bearer {r.json()['access_token']}"}

    # 2. Requester accountant_a -> 403 Forbidden
    h_req = _tok("accountant_a")
    assert (
        client.post("/api/v1/rules/validate", json=valid_payload, headers=h_req).status_code
        == 403
    )

    # 3. Admin and Approver validate valid typed AST -> valid=True, activated=False
    for role_user in ("admin", "manager_a"):
        res = client.post("/api/v1/rules/validate", json=valid_payload, headers=_tok(role_user))
        assert res.status_code == 200, res.text
        body = res.json()
        assert body == {"valid": True, "activated": False, "errors": []}

    # Active business rules registry remains untouched
    assert load_business_rules_registry(settings) == before_rules

    # 4. Reject unknown operator, raw SQL injection, protected raw table, bad rule_id, deep nesting
    h_admin = _tok("admin")

    bad_sql = {
        **valid_payload,
        "expression_ast": {"op": "eq", "sql": "DROP TABLE orders"},
    }
    r_sql = client.post("/api/v1/rules/validate", json=bad_sql, headers=h_admin)
    assert r_sql.status_code == 200
    assert r_sql.json()["valid"] is False
    assert r_sql.json()["activated"] is False
    assert r_sql.json()["errors"]

    bad_op = {
        **valid_payload,
        "expression_ast": {"op": "exec_python", "code": "__import__('os')"},
    }
    r_op = client.post("/api/v1/rules/validate", json=bad_op, headers=h_admin)
    assert r_op.json()["valid"] is False and r_op.json()["activated"] is False

    bad_prot = {
        **valid_payload,
        "expression_ast": {
            "op": "field_ref",
            "table": "raw_sources",
            "field": "payload",
        },
    }
    r_prot = client.post("/api/v1/rules/validate", json=bad_prot, headers=h_admin)
    assert r_prot.json()["valid"] is False and r_prot.json()["activated"] is False

    # Deeply nested AST > MAX_RULE_AST_DEPTH
    deep_ast: dict[str, Any] = {"op": "eq", "field": "orders.currency", "value": "VND"}
    for _ in range(12):
        deep_ast = {"op": "not", "arg": deep_ast}
    r_deep = client.post(
        "/api/v1/rules/validate",
        json={**valid_payload, "rule_id": "bad-id", "expression_ast": deep_ast},
        headers=h_admin,
    )
    assert r_deep.json()["valid"] is False and len(r_deep.json()["errors"]) >= 2

    # 5. Verify all 5/5 BE2 endpoints report ready on /health
    health = client.get("/api/v1/health").json()
    by_path = {ep["path"]: ep for ep in health["endpoints"]}
    for be2_path in (
        "POST /api/v1/session",
        "POST /api/v1/runs/{run_id}/decision",
        "POST /api/v1/runs/{run_id}/commit",
        "GET /api/v1/runs/{run_id}/audit",
        "POST /api/v1/rules/validate",
    ):
        assert by_path[be2_path]["status"] == "ready"
