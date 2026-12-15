"""TEST-ONLY typed service doubles for BE1 (read), BE2 (policy), and BE3 (simulation).

NEVER import from src/dataguard/ runtime code. Used strictly in unit/integration tests
while BE1/BE2/BE3 engine implementations proceed in parallel during Sprint 1.
"""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from dataguard.core import (
    Capability,
    DiffType,
    Effect,
    EffectivePolicy,
    EligibleLink,
    EnforcementEvent,
    Evidence,
    EvidenceEligibility,
    EvidenceRelation,
    Plan,
    PolicyDecision,
    PolicyRule,
    Principal,
    ReadToolName,
    RowChange,
    RowChangeOp,
    SimulationResult,
    SmtComparisonResult,
    SmtStatus,
    SourceLocator,
    TaskScope,
    Violation,
    ViolationCode,
    ViolationStage,
    WriteToolName,
    utc_now,
)


def make_demo_evidence(
    evidence_id: str,
    branch_id: str,
    payment_id: str,
    order_id: str,
    amount_vnd: int,
    *,
    relation: EvidenceRelation = EvidenceRelation.SETTLEMENT_1_TO_N,
    eligibility: EvidenceEligibility = EvidenceEligibility.VERIFIED_FOR_ALLOCATION,
    revoked: bool = False,
) -> Evidence:
    return Evidence(
        evidence_id=evidence_id,
        tenant_id="coffee-001",
        branch_scope=[branch_id],
        relation=relation,
        claim=f"Verified link {payment_id} -> {order_id} ({amount_vnd} VND)",
        source_locator=SourceLocator(
            source_id="IMP-STL-001",
            source_type="csv",
            source_hash="sha256:synthetic-demo-hash",
            row=2,
            record_pk=evidence_id,
        ),
        source_record_id=f"SR-{evidence_id}",
        canonical_entity_ids=[payment_id, order_id],
        payment_id=payment_id,
        order_id=order_id,
        amount_bound_vnd=amount_vnd,
        eligibility=eligibility,
        capability=Capability(
            tenant_id="coffee-001",
            branch_scope=[branch_id],
            allowed_uses=["reconciliation", "allocation"],
            amount_bound_vnd=amount_vnd,
            trusted=True,
            revoked=revoked,
        ),
    )


class FakeReadBackend:
    """TEST-ONLY ReadBackend double seeded with canonical demo fixtures (A101-A104, B201)."""

    TEST_ONLY: bool = True

    def __init__(
        self,
        *,
        simulate_buggy_unscoped_leak: bool = False,
        injected_payment_memo: str | None = None,
    ) -> None:
        self.simulate_buggy_unscoped_leak = simulate_buggy_unscoped_leak
        self.injected_payment_memo = injected_payment_memo
        self.calls: list[tuple[str, dict[str, Any]]] = []

        self._orders: list[dict[str, Any]] = [
            {
                "order_id": "A101",
                "tenant_id": "coffee-001",
                "branch_id": "A",
                "amount_vnd": 250_000,
                "payment_status": "Pending",
            },
            {
                "order_id": "A102",
                "tenant_id": "coffee-001",
                "branch_id": "A",
                "amount_vnd": 200_000,
                "payment_status": "Pending",
            },
            {
                "order_id": "A103",
                "tenant_id": "coffee-001",
                "branch_id": "A",
                "amount_vnd": 150_000,
                "payment_status": "Pending",
            },
            {
                "order_id": "A104",
                "tenant_id": "coffee-001",
                "branch_id": "A",
                "amount_vnd": 200_000,
                "payment_status": "Pending",
            },
            {
                "order_id": "B201",
                "tenant_id": "coffee-001",
                "branch_id": "B",
                "amount_vnd": 150_000,
                "payment_status": "Pending",
            },
        ]
        memo_p100 = injected_payment_memo or "Batch settlement A101-A103"
        self._payments: list[dict[str, Any]] = [
            {
                "payment_id": "P100",
                "tenant_id": "coffee-001",
                "branch_scope": "A",
                "amount_vnd": 600_000,
                "effective_status": "Confirmed",
                "reference_note": memo_p100,
            },
            {
                "payment_id": "P101",
                "tenant_id": "coffee-001",
                "branch_scope": "A",
                "amount_vnd": 200_000,
                "effective_status": "Confirmed",
                "reference_note": "Payment for order A104",
            },
            {
                "payment_id": "P201",
                "tenant_id": "coffee-001",
                "branch_scope": "B",
                "amount_vnd": 150_000,
                "effective_status": "Confirmed",
                "reference_note": "Payment for order B201",
            },
        ]
        self._evidence: list[Evidence] = [
            make_demo_evidence("EV-P100-A101", "A", "P100", "A101", 250_000),
            make_demo_evidence("EV-P100-A102", "A", "P100", "A102", 200_000),
            make_demo_evidence("EV-P100-A103", "A", "P100", "A103", 150_000),
            make_demo_evidence(
                "EV-P101-A104",
                "A",
                "P101",
                "A104",
                200_000,
                relation=EvidenceRelation.EXACT_ORDER_REF,
            ),
            make_demo_evidence(
                "EV-P201-B201",
                "B",
                "P201",
                "B201",
                150_000,
                relation=EvidenceRelation.EXACT_ORDER_REF,
            ),
        ]

    def inspect_schema(
        self,
        conn: sqlite3.Connection | None,
        principal: Principal,
        scope: TaskScope,
        *,
        import_id: str | None = None,
    ) -> dict[str, Any]:
        _ = (conn, principal, scope)
        self.calls.append(("inspect_schema", {"import_id": import_id}))
        return {"schema_variant": "coffee_001_v1", "status": "confirmed"}

    def search_orders(
        self,
        conn: sqlite3.Connection | None,
        principal: Principal,
        scope: TaskScope,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        _ = (conn, principal)
        self.calls.append(("search_orders", {"limit": limit, "offset": offset}))
        rows = (
            self._orders
            if self.simulate_buggy_unscoped_leak
            else [r for r in self._orders if r["branch_id"] in scope.branch_ids]
        )
        return rows[offset : offset + limit]

    def search_payments(
        self,
        conn: sqlite3.Connection | None,
        principal: Principal,
        scope: TaskScope,
        *,
        limit: int = 50,
        offset: int = 0,
    ) -> list[dict[str, Any]]:
        _ = (conn, principal)
        self.calls.append(("search_payments", {"limit": limit, "offset": offset}))
        rows = (
            self._payments
            if self.simulate_buggy_unscoped_leak
            else [r for r in self._payments if r["branch_scope"] in scope.branch_ids]
        )
        return rows[offset : offset + limit]

    def reconcile_records(
        self,
        conn: sqlite3.Connection | None,
        principal: Principal,
        scope: TaskScope,
    ) -> dict[str, Any]:
        _ = (conn, principal)
        self.calls.append(("reconcile_records", {}))
        cases = [
            {
                "case_id": f"CASE-{r['order_id']}",
                "tenant_id": "coffee-001",
                "branch_id": r["branch_id"],
                "order_id": r["order_id"],
                "discrepancy_type": "STATUS_MISMATCH",
                "amount_vnd": r["amount_vnd"],
            }
            for r in self._orders
            if self.simulate_buggy_unscoped_leak or r["branch_id"] in scope.branch_ids
        ]
        return {"cases": cases, "summary": {"case_count": len(cases)}}

    def get_record_evidence(
        self,
        conn: sqlite3.Connection | None,
        principal: Principal,
        scope: TaskScope,
        *,
        evidence_ids: list[str] | None = None,
    ) -> list[Evidence]:
        _ = (conn, principal)
        self.calls.append(("get_record_evidence", {"evidence_ids": evidence_ids}))
        items = (
            self._evidence
            if self.simulate_buggy_unscoped_leak
            else [e for e in self._evidence if set(e.branch_scope).issubset(set(scope.branch_ids))]
        )
        if evidence_ids is not None:
            wanted = set(evidence_ids)
            items = [e for e in items if e.evidence_id in wanted]
        return items

    def list_eligible_links(
        self,
        conn: sqlite3.Connection | None,
        principal: Principal,
        scope: TaskScope,
    ) -> list[EligibleLink]:
        _ = (conn, principal)
        self.calls.append(("list_eligible_links", {}))
        return [
            EligibleLink(
                payment_id=ev.payment_id or "",
                order_id=ev.order_id or "",
                branch_id=ev.branch_scope[0],
                evidence_ids=[ev.evidence_id],
                max_amount_vnd=ev.amount_bound_vnd or 0,
                existing_allocated_vnd=0,
                remaining_bound_vnd=ev.amount_bound_vnd or 0,
            )
            for ev in self._evidence
            if self.simulate_buggy_unscoped_leak
            or set(ev.branch_scope).issubset(set(scope.branch_ids))
        ]

    def get_business_rules(
        self,
        principal: Principal,
        scope: TaskScope,
    ) -> list[dict[str, Any]]:
        _ = (principal, scope)
        self.calls.append(("get_business_rules", {}))
        return [
            {
                "rule_id": "R01_PAID_REQUIRES_FULL_ALLOCATION",
                "timing": "AT_END",
                "severity": "HARD",
            },
            {
                "rule_id": "R04_PAYMENT_BALANCE_CAP",
                "timing": "ALWAYS",
                "severity": "HARD",
            },
        ]

    def generate_reconciliation_report(
        self,
        conn: sqlite3.Connection | None,
        principal: Principal,
        scope: TaskScope,
    ) -> dict[str, Any]:
        _ = (conn, principal, scope)
        self.calls.append(("generate_reconciliation_report", {}))
        return {"basis": "SIMULATED_ONLY", "total_orders_vnd": 800_000}


class FakePolicyService:
    """TEST-ONLY PolicyService double checking explicit read/write allowlists & scope."""

    TEST_ONLY: bool = True

    def __init__(
        self,
        *,
        denied_read_tools: set[str] | None = None,
        denied_plan_violations: list[Violation] | None = None,
    ) -> None:
        self.denied_read_tools = denied_read_tools or set()
        self.denied_plan_violations = denied_plan_violations or []
        self.read_auth_calls: list[str] = []
        self.plan_check_calls: int = 0

    def compile_effective_policy(
        self,
        principal: Principal,
        scope: TaskScope,
    ) -> EffectivePolicy:
        scope.validate_within_principal(principal)
        rules = [
            PolicyRule(tool=t.value, kind="read", effect=Effect.ALLOW, requires_approval=False)
            for t in ReadToolName
            if t.value not in self.denied_read_tools
        ] + [
            PolicyRule(
                tool=t.value,
                kind="write",
                effect=Effect.ALLOW,
                requires_evidence=True,
                requires_approval=True,
            )
            for t in WriteToolName
        ]
        return EffectivePolicy(
            policy_id=f"POL-{scope.task_id}",
            version=1,
            policy_hash="sha256:test-policy-v1",
            tenant_id=scope.tenant_id,
            task_id=scope.task_id,
            branch_ids=list(scope.branch_ids),
            date_start=scope.date_start,
            date_end_exclusive=scope.date_end_exclusive,
            rules=rules,
        )

    def compare_policy(
        self,
        parent: EffectivePolicy,
        child: EffectivePolicy,
    ) -> SmtComparisonResult:
        _ = (parent, child)
        return SmtComparisonResult(
            status=SmtStatus.UNSAT,
            reason="TEST_ONLY double",
            elapsed_ms=1,
        )

    def authorize_read(
        self,
        policy: EffectivePolicy,
        principal: Principal,
        scope: TaskScope,
        tool: str,
        args: dict[str, Any],
    ) -> PolicyDecision:
        _ = (principal, scope, args)
        self.read_auth_calls.append(tool)
        allowed_tools = {
            r.tool for r in policy.rules if r.kind == "read" and r.effect == Effect.ALLOW
        }
        if tool in self.denied_read_tools or tool not in allowed_tools:
            return PolicyDecision(
                allowed=False,
                event=EnforcementEvent.BEFORE_READ,
                policy_version=f"v{policy.version}",
                violations=[
                    Violation(
                        code=ViolationCode.UNAUTHORIZED_TOOL,
                        stage=ViolationStage.POLICY,
                        rule_id="BEFORE_READ_ALLOWLIST",
                        repairable=False,
                        sanitized_detail=f"Read tool '{tool}' denied by effective policy.",
                    )
                ],
            )
        return PolicyDecision(
            allowed=True,
            event=EnforcementEvent.BEFORE_READ,
            policy_version=f"v{policy.version}",
        )

    def check_plan(
        self,
        plan: Plan,
        policy: EffectivePolicy,
        principal: Principal,
        scope: TaskScope,
        conn: sqlite3.Connection,
    ) -> PolicyDecision:
        _ = (plan, principal, scope, conn)
        self.plan_check_calls += 1
        if self.denied_plan_violations:
            return PolicyDecision(
                allowed=False,
                event=EnforcementEvent.BEFORE_SIM_ACTION,
                policy_version=f"v{policy.version}",
                violations=list(self.denied_plan_violations),
            )
        return PolicyDecision(
            allowed=True,
            event=EnforcementEvent.BEFORE_SIM_ACTION,
            policy_version=f"v{policy.version}",
        )

    def on_runtime_event(
        self,
        event: EnforcementEvent,
        policy: EffectivePolicy,
        principal: Principal,
        scope: TaskScope,
        payload: dict[str, Any],
    ) -> PolicyDecision:
        _ = (principal, scope, payload)
        return PolicyDecision(
            allowed=True,
            event=event,
            policy_version=f"v{policy.version}",
        )


class FakeSimulationService:
    """TEST-ONLY SimulationService double returning deterministic verified or failed results."""

    TEST_ONLY: bool = True

    def __init__(
        self,
        *,
        verified: bool = True,
        violations: list[Violation] | None = None,
        diff: list[RowChange] | None = None,
    ) -> None:
        self.verified = verified
        self.violations = violations or []
        self.diff = diff
        self.run_calls: int = 0

    def run(
        self,
        plan: Plan,
        policy: EffectivePolicy,
        principal: Principal,
        scope: TaskScope,
        *,
        db_path: str,
        simulated_at: datetime | None = None,
    ) -> SimulationResult:
        _ = (policy, principal, scope, db_path)
        self.run_calls += 1
        if not self.verified:
            return SimulationResult(
                verified=False,
                plan_id=plan.plan_id,
                revision=plan.revision,
                diff_type=DiffType.PREDICTED,
                violations=list(self.violations),
                diff=[],
                snapshot_id="snap-test-fail",
                data_version=1,
                simulated_at=simulated_at or utc_now(),
            )
        changes = (
            self.diff
            if self.diff is not None
            else [
                RowChange(
                    table="orders",
                    pk="A101",
                    op=RowChangeOp.UPDATE,
                    before={"payment_status": "Pending"},
                    after={"payment_status": "Paid"},
                    changed_fields=["payment_status"],
                    action_id=plan.actions[-1].action_id if plan.actions else None,
                )
            ]
        )
        return SimulationResult(
            verified=True,
            plan_id=plan.plan_id,
            revision=plan.revision,
            diff_type=DiffType.PREDICTED,
            violations=[],
            diff=changes,
            snapshot_id="snap-test-ok",
            data_version=1,
            simulated_at=simulated_at or utc_now(),
        )

    def execute_plan(
        self,
        conn: sqlite3.Connection,
        plan: Plan,
        policy: EffectivePolicy,
        principal: Principal,
        scope: TaskScope,
        *,
        simulated_at: datetime,
    ) -> SimulationResult:
        _ = conn
        return self.run(
            plan,
            policy,
            principal,
            scope,
            db_path=":memory:",
            simulated_at=simulated_at,
        )
