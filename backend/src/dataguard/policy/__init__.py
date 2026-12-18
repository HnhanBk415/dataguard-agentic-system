"""Policy Enforcement Engine: typed DSL, compiler, capability, budgets, and runtime hooks."""

from .budgets import CumulativeBudgetTracker, extract_action_record_keys, snapshot_budget_metrics
from .capability import verify_action_evidence
from .compiler import PolicyCompiler, PolicyEscalationError, compute_effective_policy_hash
from .dsl import (
    MANDATORY_PROTECTED_TABLES,
    ApprovedBusinessRuleSpec,
    BusinessRulesRegistry,
    EnterprisePolicyDocument,
    PolicyDSLValidationError,
    evaluate_arg_constraint,
    load_business_rules_registry,
    load_enterprise_policy,
    parse_enterprise_policy,
    validate_arg_constraint,
    validate_policy_rule,
)
from .enforcer import PolicyEnforcer, evaluate_policy_rules
from .events import DefaultPolicyService, PolicyEngine
from .smt_compare import compare_policy

__all__ = [
    "ApprovedBusinessRuleSpec",
    "BusinessRulesRegistry",
    "CumulativeBudgetTracker",
    "DefaultPolicyService",
    "EnterprisePolicyDocument",
    "MANDATORY_PROTECTED_TABLES",
    "PolicyCompiler",
    "PolicyDSLValidationError",
    "PolicyEnforcer",
    "PolicyEngine",
    "PolicyEscalationError",
    "compare_policy",
    "compute_effective_policy_hash",
    "evaluate_arg_constraint",
    "evaluate_policy_rules",
    "extract_action_record_keys",
    "load_business_rules_registry",
    "load_enterprise_policy",
    "parse_enterprise_policy",
    "snapshot_budget_metrics",
    "validate_arg_constraint",
    "validate_policy_rule",
    "verify_action_evidence",
]
