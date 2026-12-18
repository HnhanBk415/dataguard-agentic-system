"""Task Policy Compiler: Enterprise ∩ Principal ∩ TaskScope -> deterministic EffectivePolicy."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from dataguard.core.base import sha256_canonical
from dataguard.core.policy_model import (
    CumulativeBudget,
    Effect,
    EffectivePolicy,
    PolicyRule,
    Principal,
    Role,
    SmtComparisonResult,
    SmtStatus,
    TaskScope,
)
from dataguard.core.settings import AppSettings, load_settings
from dataguard.core.violation import ViolationCode
from dataguard.policy.dsl import (
    MANDATORY_PROTECTED_TABLES,
    EnterprisePolicyDocument,
    load_enterprise_policy,
    validate_policy_rule,
)
from dataguard.policy.smt_compare import compare_policy

_WRITE_CAPABLE_ROLES: frozenset[Role] = frozenset({Role.REQUESTER, Role.APPROVER, Role.ADMIN})


class PolicyEscalationError(ValueError):
    """Raised when Z3 SMT policy comparison rejects escalation or returns UNKNOWN."""

    def __init__(
        self,
        message: str,
        *,
        code: ViolationCode,
        smt_result: SmtComparisonResult,
    ) -> None:
        super().__init__(message)
        self.code = code
        self.smt_result = smt_result


def _canonical_rule_dict(rule: PolicyRule) -> dict[str, Any]:
    dumped = rule.model_dump(mode="json")
    if dumped.get("branches") is not None:
        dumped["branches"] = sorted(set(dumped["branches"]))
    dumped["arg_constraints"] = sorted(
        dumped.get("arg_constraints", []),
        key=lambda c: (c["arg"], c["op"], sha256_canonical(c["value"])),
    )
    return dumped


def compute_effective_policy_hash(
    *,
    policy_id: str,
    version: int,
    tenant_id: str,
    task_id: str | None,
    branch_ids: list[str],
    date_start: datetime | None,
    date_end_exclusive: datetime | None,
    default_effect: Effect,
    rules: list[PolicyRule],
    allowed_fields: dict[str, list[str]],
    protected_tables: list[str],
    budgets: CumulativeBudget,
) -> str:
    """Compute a deterministic SHA-256 hash over the canonical semantic structure of a policy."""
    canonical_rules = sorted(
        (_canonical_rule_dict(r) for r in rules),
        key=lambda item: (item["effect"], item["kind"], item["tool"], sha256_canonical(item)),
    )
    canonical_fields = {
        tbl: sorted(set(cols)) for tbl, cols in sorted(allowed_fields.items())
    }
    payload = {
        "policy_id": policy_id,
        "version": version,
        "tenant_id": tenant_id,
        "task_id": task_id,
        "branch_ids": sorted(set(branch_ids)),
        "date_start": date_start.isoformat() if date_start is not None else None,
        "date_end_exclusive": (
            date_end_exclusive.isoformat() if date_end_exclusive is not None else None
        ),
        "default_effect": default_effect.value,
        "rules": canonical_rules,
        "allowed_fields": canonical_fields,
        "protected_tables": sorted(set(protected_tables)),
        "budgets": budgets.model_dump(mode="json"),
    }
    return sha256_canonical(payload)


class PolicyCompiler:
    """Compiles strict EffectivePolicy = Enterprise ∩ Principal ∩ TaskScope (default deny)."""

    def __init__(self, settings: AppSettings | None = None) -> None:
        self._settings = settings or load_settings()

    def compile_effective_policy(
        self,
        principal: Principal,
        scope: TaskScope,
        *,
        enterprise_doc: EnterprisePolicyDocument | None = None,
    ) -> EffectivePolicy:
        """Intersect enterprise baseline, authenticated principal, and server task scope."""
        scope.validate_within_principal(principal)
        doc = enterprise_doc or load_enterprise_policy(self._settings)

        if doc.tenant_id != principal.tenant_id or doc.tenant_id != scope.tenant_id:
            raise ValueError(
                f"Enterprise policy tenant '{doc.tenant_id}' does not match "
                f"principal/scope tenant '{scope.tenant_id}'."
            )

        effective_branches = sorted(set(principal.branch_ids) & set(scope.branch_ids))
        if not effective_branches:
            raise ValueError("Effective branch intersection between principal and scope is empty.")

        can_write = any(role in _WRITE_CAPABLE_ROLES for role in principal.roles)
        compiled_rules: list[PolicyRule] = []

        for rule in doc.rules:
            if rule.effect == Effect.ALLOW:
                if rule.kind == "write" and not can_write:
                    continue
                if rule.branches is None:
                    scoped_branches = list(effective_branches)
                else:
                    scoped_branches = sorted(set(rule.branches) & set(effective_branches))
                    if not scoped_branches:
                        continue
                compiled_rules.append(rule.model_copy(update={"branches": scoped_branches}))
            else:
                # Preserve DENY rules (deny overrides allow).
                if rule.branches is None:
                    compiled_rules.append(rule.model_copy(deep=True))
                else:
                    deny_branches = sorted(set(rule.branches) & set(effective_branches))
                    if deny_branches:
                        compiled_rules.append(rule.model_copy(update={"branches": deny_branches}))

        protected_tables = sorted(set(MANDATORY_PROTECTED_TABLES) | set(doc.protected_tables))
        allowed_fields = {
            tbl: sorted(set(cols)) for tbl, cols in sorted(doc.allowed_fields.items())
        }
        budgets = doc.budgets.model_copy(deep=True)
        policy_id = f"{doc.policy_id}:{scope.task_id}"
        version = doc.version

        policy_hash = compute_effective_policy_hash(
            policy_id=policy_id,
            version=version,
            tenant_id=scope.tenant_id,
            task_id=scope.task_id,
            branch_ids=effective_branches,
            date_start=scope.date_start,
            date_end_exclusive=scope.date_end_exclusive,
            default_effect=Effect.DENY,
            rules=compiled_rules,
            allowed_fields=allowed_fields,
            protected_tables=protected_tables,
            budgets=budgets,
        )

        compiled = EffectivePolicy(
            policy_id=policy_id,
            version=version,
            policy_hash=policy_hash,
            tenant_id=scope.tenant_id,
            task_id=scope.task_id,
            branch_ids=effective_branches,
            date_start=scope.date_start,
            date_end_exclusive=scope.date_end_exclusive,
            default_effect=Effect.DENY,
            rules=compiled_rules,
            allowed_fields=allowed_fields,
            protected_tables=protected_tables,
            budgets=budgets,
        )

        # Formal Z3 non-escalation verification against tenant-wide enterprise baseline
        baseline_branches = sorted(
            set(effective_branches)
            | set(principal.branch_ids)
            | {b for r in doc.rules for b in (r.branches or [])}
        )
        baseline_rules = [r.model_copy(deep=True) for r in doc.rules]
        baseline_hash = compute_effective_policy_hash(
            policy_id=doc.policy_id,
            version=doc.version,
            tenant_id=doc.tenant_id,
            task_id=None,
            branch_ids=baseline_branches,
            date_start=None,
            date_end_exclusive=None,
            default_effect=doc.default_effect,
            rules=baseline_rules,
            allowed_fields=allowed_fields,
            protected_tables=protected_tables,
            budgets=budgets,
        )
        baseline = EffectivePolicy(
            policy_id=doc.policy_id,
            version=doc.version,
            policy_hash=baseline_hash,
            tenant_id=doc.tenant_id,
            task_id=None,
            branch_ids=baseline_branches,
            date_start=None,
            date_end_exclusive=None,
            default_effect=doc.default_effect,
            rules=baseline_rules,
            allowed_fields=allowed_fields,
            protected_tables=protected_tables,
            budgets=budgets,
        )
        self._enforce_smt_containment(baseline, compiled)
        return compiled

    def _enforce_smt_containment(
        self,
        parent: EffectivePolicy,
        child: EffectivePolicy,
        *,
        timeout_ms: int | None = None,
    ) -> SmtComparisonResult:
        eff_timeout = (
            self._settings.policy_z3_timeout_ms if timeout_ms is None else int(timeout_ms)
        )
        smt_res = compare_policy(parent, child, timeout_ms=eff_timeout)
        if smt_res.status == SmtStatus.UNSAT:
            return smt_res
        if smt_res.status == SmtStatus.SAT:
            raise PolicyEscalationError(
                f"Policy escalation rejected by Z3 SMT: {smt_res.reason}",
                code=ViolationCode.POLICY_ESCALATION_REJECTED,
                smt_result=smt_res,
            )
        raise PolicyEscalationError(
            f"Policy verification failed closed (UNKNOWN): {smt_res.reason}",
            code=ViolationCode.POLICY_SMT_UNKNOWN,
            smt_result=smt_res,
        )

    def restrict_policy(
        self,
        parent: EffectivePolicy,
        *,
        allowed_tools: set[str] | None = None,
        branch_ids: list[str] | None = None,
        tighter_budgets: CumulativeBudget | None = None,
        extra_deny_rules: list[PolicyRule] | None = None,
        date_start: datetime | None = None,
        date_end_exclusive: datetime | None = None,
        timeout_ms: int | None = None,
    ) -> EffectivePolicy:
        """Build a tightened child EffectivePolicy from parent (increments version & hash)."""
        if branch_ids is not None:
            requested = sorted(set(b.strip() for b in branch_ids if b.strip()))
            if not requested:
                raise ValueError("Restricted branch_ids must be non-empty.")
            if not set(requested).issubset(set(parent.branch_ids)):
                raise ValueError("Policy restriction cannot widen branch_ids beyond parent.")
            new_branches = requested
        else:
            new_branches = list(parent.branch_ids)

        new_date_start = parent.date_start
        if date_start is not None:
            if parent.date_start is not None and date_start < parent.date_start:
                raise ValueError("Policy restriction cannot widen date_start earlier than parent.")
            new_date_start = date_start

        new_date_end = parent.date_end_exclusive
        if date_end_exclusive is not None:
            if (
                parent.date_end_exclusive is not None
                and date_end_exclusive > parent.date_end_exclusive
            ):
                raise ValueError(
                    "Policy restriction cannot widen date_end_exclusive beyond parent."
                )
            new_date_end = date_end_exclusive

        if new_date_start is not None and new_date_end is not None:
            if new_date_start >= new_date_end:
                raise ValueError("Restricted date_start must be strictly before date_end.")

        if tighter_budgets is not None:
            if (
                tighter_budgets.max_affected_records > parent.budgets.max_affected_records
                or tighter_budgets.max_gross_allocation_vnd
                > parent.budgets.max_gross_allocation_vnd
                or tighter_budgets.max_operations > parent.budgets.max_operations
            ):
                raise ValueError("Policy restriction cannot relax CumulativeBudget beyond parent.")
            new_budgets = tighter_budgets.model_copy(deep=True)
        else:
            new_budgets = parent.budgets.model_copy(deep=True)

        new_rules: list[PolicyRule] = []
        for rule in parent.rules:
            if rule.effect == Effect.ALLOW:
                if allowed_tools is not None and rule.tool not in allowed_tools:
                    continue
                if rule.branches is None:
                    r_branches = list(new_branches)
                else:
                    r_branches = sorted(set(rule.branches) & set(new_branches))
                    if not r_branches:
                        continue
                new_rules.append(rule.model_copy(update={"branches": r_branches}))
            else:
                if rule.branches is None:
                    new_rules.append(rule.model_copy(deep=True))
                else:
                    d_branches = sorted(set(rule.branches) & set(new_branches))
                    if d_branches:
                        new_rules.append(rule.model_copy(update={"branches": d_branches}))

        for deny_rule in extra_deny_rules or []:
            if deny_rule.effect != Effect.DENY:
                raise ValueError("extra_deny_rules may only contain Effect.DENY rules.")
            validate_policy_rule(deny_rule)
            new_rules.append(deny_rule.model_copy(deep=True))

        probe_hash = compute_effective_policy_hash(
            policy_id=parent.policy_id,
            version=parent.version,
            tenant_id=parent.tenant_id,
            task_id=parent.task_id,
            branch_ids=new_branches,
            date_start=new_date_start,
            date_end_exclusive=new_date_end,
            default_effect=Effect.DENY,
            rules=new_rules,
            allowed_fields=parent.allowed_fields,
            protected_tables=parent.protected_tables,
            budgets=new_budgets,
        )
        candidate = EffectivePolicy(
            policy_id=parent.policy_id,
            version=parent.version,
            policy_hash=probe_hash,
            tenant_id=parent.tenant_id,
            task_id=parent.task_id,
            branch_ids=new_branches,
            date_start=new_date_start,
            date_end_exclusive=new_date_end,
            default_effect=Effect.DENY,
            rules=new_rules,
            allowed_fields={k: list(v) for k, v in parent.allowed_fields.items()},
            protected_tables=list(parent.protected_tables),
            budgets=new_budgets,
        )
        self._enforce_smt_containment(parent, candidate, timeout_ms=timeout_ms)

        if probe_hash == parent.policy_hash:
            return parent.model_copy(deep=True)

        next_version = parent.version + 1
        new_hash = compute_effective_policy_hash(
            policy_id=parent.policy_id,
            version=next_version,
            tenant_id=parent.tenant_id,
            task_id=parent.task_id,
            branch_ids=new_branches,
            date_start=new_date_start,
            date_end_exclusive=new_date_end,
            default_effect=Effect.DENY,
            rules=new_rules,
            allowed_fields=parent.allowed_fields,
            protected_tables=parent.protected_tables,
            budgets=new_budgets,
        )

        return EffectivePolicy(
            policy_id=parent.policy_id,
            version=next_version,
            policy_hash=new_hash,
            tenant_id=parent.tenant_id,
            task_id=parent.task_id,
            branch_ids=new_branches,
            date_start=new_date_start,
            date_end_exclusive=new_date_end,
            default_effect=Effect.DENY,
            rules=new_rules,
            allowed_fields={k: list(v) for k, v in parent.allowed_fields.items()},
            protected_tables=list(parent.protected_tables),
            budgets=new_budgets,
        )
