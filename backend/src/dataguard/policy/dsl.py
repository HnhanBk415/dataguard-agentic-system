"""Typed Policy DSL loader, Business Rules registry, and pure argument constraint evaluator."""

from __future__ import annotations

import re
from enum import Enum
from typing import Any, Literal

from pydantic import Field, StrictInt, ValidationError, model_validator

from dataguard.core.base import StrictModel
from dataguard.core.contracts import TOOL_CATALOGUE
from dataguard.core.plan import ActionKind, ReadToolName, WriteToolName
from dataguard.core.policy_model import ArgConstraint, ArgOp, CumulativeBudget, Effect, PolicyRule
from dataguard.core.settings import AppSettings, load_settings

MAX_REGEX_LENGTH = 256
MANDATORY_PROTECTED_TABLES: tuple[str, ...] = ("raw_sources", "source_records", "payments")


class PolicyDSLValidationError(ValueError):
    """Raised when a policy DSL or business rules document fails strict schema/AST validation."""


def is_strict_int(value: Any) -> bool:
    """Return True iff value is an int and explicitly NOT a bool."""
    return isinstance(value, int) and not isinstance(value, bool)


def _normalize_scalar(value: Any) -> Any:
    if isinstance(value, Enum):
        return value.value
    return value


def _is_supported_primitive(value: Any) -> bool:
    norm = _normalize_scalar(value)
    return isinstance(norm, (str, bool)) or is_strict_int(norm)


def _values_equal_strict(actual: Any, expected: Any) -> bool:
    a = _normalize_scalar(actual)
    e = _normalize_scalar(expected)
    if isinstance(a, bool) != isinstance(e, bool):
        return False
    if is_strict_int(a) and is_strict_int(e):
        return a == e
    if isinstance(a, str) and isinstance(e, str):
        return a == e
    if isinstance(a, bool) and isinstance(e, bool):
        return a == e
    return False


def validate_arg_constraint(constraint: ArgConstraint) -> None:
    """Validate that an ArgConstraint operator and literal value form a legal typed AST node."""
    op = constraint.op
    val = _normalize_scalar(constraint.value)

    if op in (ArgOp.LT, ArgOp.LE, ArgOp.GT, ArgOp.GE):
        if not is_strict_int(val):
            raise PolicyDSLValidationError(
                f"Constraint on '{constraint.arg}' with op '{op.value}' requires an integer value."
            )
        return

    if op in (ArgOp.IN, ArgOp.NOT_IN):
        if not isinstance(val, list) or not val:
            raise PolicyDSLValidationError(
                f"Constraint on '{constraint.arg}' with op '{op.value}' requires a non-empty list."
            )
        has_bool = False
        has_int = False
        for item in val:
            if not _is_supported_primitive(item):
                raise PolicyDSLValidationError(
                    f"Constraint on '{constraint.arg}' with op '{op.value}' contains unsupported "
                    f"element type: {type(item).__name__}."
                )
            norm_item = _normalize_scalar(item)
            if isinstance(norm_item, bool):
                has_bool = True
            elif is_strict_int(norm_item):
                has_int = True
        if has_bool and has_int:
            raise PolicyDSLValidationError(
                f"Constraint on '{constraint.arg}' cannot mix bool and int elements."
            )
        return

    if op == ArgOp.REGEX:
        if not isinstance(val, str) or not val:
            raise PolicyDSLValidationError(
                f"Constraint on '{constraint.arg}' with op 'regex' requires a non-empty string."
            )
        if len(val) > MAX_REGEX_LENGTH:
            raise PolicyDSLValidationError(
                f"Regex constraint on '{constraint.arg}' exceeds max length {MAX_REGEX_LENGTH}."
            )
        try:
            re.compile(val)
        except re.error as exc:
            raise PolicyDSLValidationError(
                f"Invalid regex pattern on '{constraint.arg}': {exc}"
            ) from exc
        return

    if op in (ArgOp.EQ, ArgOp.NEQ):
        if not _is_supported_primitive(val):
            raise PolicyDSLValidationError(
                f"Constraint on '{constraint.arg}' with op '{op.value}' requires str, int, or bool."
            )
        return

    raise PolicyDSLValidationError(f"Unsupported argument operator: {op}")


def validate_policy_rule(rule: PolicyRule) -> None:
    """Validate that a PolicyRule targets a frozen catalogue tool with legal kind and AST nodes."""
    if rule.tool not in TOOL_CATALOGUE:
        raise PolicyDSLValidationError(f"Unknown tool in policy rule: '{rule.tool}'.")

    contract = TOOL_CATALOGUE[rule.tool]
    if rule.kind == "read":
        try:
            ReadToolName(rule.tool)
        except ValueError as exc:
            raise PolicyDSLValidationError(
                f"Tool '{rule.tool}' is not a valid read tool for kind='read'."
            ) from exc
        if contract.kind != ActionKind.READ:
            raise PolicyDSLValidationError(
                f"Tool '{rule.tool}' catalogue kind mismatch for kind='read'."
            )
    elif rule.kind == "write":
        try:
            WriteToolName(rule.tool)
        except ValueError as exc:
            raise PolicyDSLValidationError(
                f"Tool '{rule.tool}' is not a valid write tool for kind='write'."
            ) from exc
        if contract.kind != ActionKind.WRITE:
            raise PolicyDSLValidationError(
                f"Tool '{rule.tool}' catalogue kind mismatch for kind='write'."
            )
    else:
        raise PolicyDSLValidationError(f"Invalid rule kind: '{rule.kind}'.")

    if rule.branches is not None:
        cleaned = [b.strip() for b in rule.branches if isinstance(b, str) and b.strip()]
        if not cleaned or len(cleaned) != len(rule.branches) or len(cleaned) != len(set(cleaned)):
            raise PolicyDSLValidationError(
                f"Rule for tool '{rule.tool}' has empty or duplicate branch entries."
            )

    for constraint in rule.arg_constraints:
        validate_arg_constraint(constraint)


class EnterprisePolicyDocument(StrictModel):
    """Typed baseline enterprise policy document loaded from enterprise_policy.yaml."""

    policy_id: str = Field(min_length=1)
    version: StrictInt = Field(ge=1)
    tenant_id: str = Field(min_length=1)
    default_effect: Effect = Effect.DENY
    protected_tables: list[str] = Field(
        default_factory=lambda: list(MANDATORY_PROTECTED_TABLES)
    )
    allowed_fields: dict[str, list[str]] = Field(default_factory=dict)
    budgets: CumulativeBudget = Field(default_factory=CumulativeBudget)
    rules: list[PolicyRule] = Field(default_factory=list)

    @model_validator(mode="after")
    def _validate_ast(self) -> EnterprisePolicyDocument:
        if self.default_effect != Effect.DENY:
            raise ValueError("Enterprise policy must enforce default_effect='deny' (fail-closed).")
        for tbl in self.protected_tables:
            if not tbl.strip():
                raise ValueError("protected_tables must not contain blank table names.")
        for tbl, cols in self.allowed_fields.items():
            if not tbl.strip():
                raise ValueError("allowed_fields keys must be non-empty table names.")
            if any(not c.strip() for c in cols):
                raise ValueError(f"allowed_fields for '{tbl}' contains blank column names.")
        for rule in self.rules:
            validate_policy_rule(rule)
        return self


class ApprovedBusinessRuleSpec(StrictModel):
    """Single admin-approved business rule specification (never free-text LLM input)."""

    rule_id: str = Field(min_length=1)
    timing: Literal["ALWAYS", "AT_END"]
    severity: Literal["HARD", "SOFT"]
    description: str = Field(min_length=1)


class BusinessRulesRegistry(StrictModel):
    """Admin-approved versioned business rules registry loaded from business_rules.yaml."""

    version: StrictInt = Field(ge=1)
    status: Literal["approved"]
    tenant_id: str = Field(min_length=1)
    rules: list[ApprovedBusinessRuleSpec] = Field(min_length=1)

    @property
    def rule_version_str(self) -> str:
        return f"rules-v{self.version}"


def parse_enterprise_policy(raw: dict[str, Any]) -> EnterprisePolicyDocument:
    """Parse and strictly validate a raw dict into an EnterprisePolicyDocument."""
    if not isinstance(raw, dict):
        raise PolicyDSLValidationError("Enterprise policy document must be a mapping object.")
    try:
        return EnterprisePolicyDocument.model_validate(raw)
    except (ValidationError, ValueError) as exc:
        raise PolicyDSLValidationError(f"Invalid enterprise policy DSL: {exc}") from exc


def load_enterprise_policy(
    settings: AppSettings | None = None,
    *,
    filename: str = "enterprise_policy.yaml",
) -> EnterprisePolicyDocument:
    """Load and validate enterprise_policy.yaml from the configured config directory."""
    app_settings = settings or load_settings()
    raw = app_settings.load_yaml_config(filename)
    if not raw:
        raise PolicyDSLValidationError(f"Enterprise policy file '{filename}' is missing or empty.")
    return parse_enterprise_policy(raw)


def load_business_rules_registry(
    settings: AppSettings | None = None,
    *,
    filename: str = "business_rules.yaml",
) -> BusinessRulesRegistry:
    """Load and validate admin-approved business_rules.yaml from the configured config directory."""
    app_settings = settings or load_settings()
    raw = app_settings.load_yaml_config(filename)
    if not raw:
        raise PolicyDSLValidationError(f"Business rules file '{filename}' is missing or empty.")
    try:
        return BusinessRulesRegistry.model_validate(raw)
    except (ValidationError, ValueError) as exc:
        raise PolicyDSLValidationError(f"Invalid business rules registry: {exc}") from exc


def evaluate_arg_constraint(
    constraint: ArgConstraint,
    args: dict[str, Any],
) -> tuple[bool, str]:
    """Evaluate one typed ArgConstraint against tool args with strict missing-arg fail-closed.

    Semantics mirror the Sprint 3 Z3 SMT encoder 1:1:
    - Missing or None constrained argument ALWAYS evaluates to False (fail-closed).
    - Python bool is never accepted as an integer in numeric comparisons.
    """
    if constraint.arg not in args or args[constraint.arg] is None:
        return (False, f"Required constrained argument '{constraint.arg}' is missing.")

    actual = _normalize_scalar(args[constraint.arg])
    expected = _normalize_scalar(constraint.value)
    op = constraint.op

    if op == ArgOp.EQ:
        ok = _values_equal_strict(actual, expected)
        return (ok, "" if ok else f"Argument '{constraint.arg}' does not equal required value.")

    if op == ArgOp.NEQ:
        ok = not _values_equal_strict(actual, expected)
        return (ok, "" if ok else f"Argument '{constraint.arg}' matches forbidden value.")

    if op == ArgOp.IN:
        if not isinstance(expected, list):
            return (False, f"Constraint '{constraint.arg}' has malformed 'in' domain.")
        ok = any(_values_equal_strict(actual, item) for item in expected)
        return (ok, "" if ok else f"Argument '{constraint.arg}' is outside allowed value set.")

    if op == ArgOp.NOT_IN:
        if not isinstance(expected, list):
            return (False, f"Constraint '{constraint.arg}' has malformed 'not_in' domain.")
        ok = not any(_values_equal_strict(actual, item) for item in expected)
        return (ok, "" if ok else f"Argument '{constraint.arg}' is in a forbidden value set.")

    if op in (ArgOp.LT, ArgOp.LE, ArgOp.GT, ArgOp.GE):
        if not is_strict_int(actual) or not is_strict_int(expected):
            return (
                False,
                f"Argument '{constraint.arg}' requires an integer for '{op.value}' comparison.",
            )
        if op == ArgOp.LT:
            ok = actual < expected
        elif op == ArgOp.LE:
            ok = actual <= expected
        elif op == ArgOp.GT:
            ok = actual > expected
        else:
            ok = actual >= expected
        return (
            ok,
            ""
            if ok
            else f"Argument '{constraint.arg}' violates numeric bound ({op.value} {expected}).",
        )

    if op == ArgOp.REGEX:
        if not isinstance(actual, str) or not isinstance(expected, str):
            return (False, f"Argument '{constraint.arg}' requires a string for regex matching.")
        ok = re.search(expected, actual) is not None
        return (ok, "" if ok else f"Argument '{constraint.arg}' does not match required pattern.")

    return (False, f"Unsupported operator '{op}' on argument '{constraint.arg}'.")


RULE_ID_PATTERN = re.compile(r"^[A-Z0-9_-]{3,64}$")
MAX_RULE_AST_DEPTH = 10
ALLOWED_RULE_AST_OPS: frozenset[str] = frozenset(
    {
        "and",
        "or",
        "not",
        "eq",
        "neq",
        "lt",
        "le",
        "gt",
        "ge",
        "in",
        "not_in",
        "forall",
        "implies",
        "sum_le",
        "field_ref",
    }
)
_FORBIDDEN_AST_KEYS: frozenset[str] = frozenset(
    {"sql", "raw_sql", "query", "python", "code", "eval", "exec", "script"}
)
_SQL_FRAGMENT_RE = re.compile(
    r"\b(SELECT|DROP|UPDATE|DELETE|INSERT|ALTER|TRUNCATE|UNION|EXEC|PRAGMA)\b|;|--",
    re.IGNORECASE,
)
_CODE_FRAGMENT_RE = re.compile(r"(__import__|eval\s*\(|exec\s*\(|lambda\s+)")

ALLOWED_RULE_DOMAIN_SCHEMA: dict[str, frozenset[str]] = {
    "orders": frozenset(
        {
            "order_id",
            "tenant_id",
            "branch_id",
            "order_date",
            "amount_vnd",
            "currency",
            "payment_status",
        }
    ),
    "payments": frozenset(
        {
            "payment_id",
            "tenant_id",
            "provider_id",
            "branch_scope",
            "amount_vnd",
            "currency",
            "effective_status",
            "occurred_at",
        }
    ),
    "payment_allocations": frozenset(
        {
            "allocation_id",
            "tenant_id",
            "payment_id",
            "order_id",
            "amount_vnd",
            "evidence_id",
            "status",
        }
    ),
    "settlement_records": frozenset(
        {
            "settlement_id",
            "tenant_id",
            "payment_id",
            "order_id",
            "amount_vnd",
            "evidence_id",
            "eligibility",
        }
    ),
    "evidence": frozenset(
        {
            "evidence_id",
            "tenant_id",
            "relation",
            "payment_id",
            "order_id",
            "amount_bound_vnd",
            "eligibility",
            "revoked",
        }
    ),
    "review_cases": frozenset(
        {"case_id", "tenant_id", "branch_id", "order_id", "payment_id", "reason_code", "status"}
    ),
    "payment_source_links": frozenset(
        {"link_id", "tenant_id", "payment_id", "source_record_id", "verified_by_rule"}
    ),
}


def validate_rule_expression_ast(
    *,
    rule_id: str,
    timing: str,
    severity: str,
    expression_ast: dict[str, Any],
    description: str,
) -> list[str]:
    """Validate a proposed typed rule AST safely without activating it at runtime."""
    errors: list[str] = []

    if not RULE_ID_PATTERN.fullmatch(rule_id):
        errors.append(
            f"rule_id '{rule_id}' must match ^[A-Z0-9_]{{3,64}}$."
        )
    if timing not in ("ALWAYS", "AT_END"):
        errors.append(f"Unsupported rule timing '{timing}'.")
    if severity not in ("HARD", "SOFT"):
        errors.append(f"Unsupported rule severity '{severity}'.")
    if not description.strip() or _SQL_FRAGMENT_RE.search(description):
        errors.append("Rule description must be non-empty plain text without raw SQL.")

    if not isinstance(expression_ast, dict) or not expression_ast:
        errors.append("expression_ast must be a non-empty typed AST object.")
        return errors

    def _validate_field_reference(ref: str, path: str) -> None:
        if _SQL_FRAGMENT_RE.search(ref) or _CODE_FRAGMENT_RE.search(ref):
            errors.append(f"{path}: field reference contains forbidden SQL/code syntax.")
            return
        if "." in ref:
            parts = ref.split(".")
            if len(parts) != 2 or not all(parts):
                errors.append(f"{path}: malformed dotted field reference '{ref}'.")
                return
            tbl, col = parts
            if tbl in MANDATORY_PROTECTED_TABLES and tbl != "payments":
                errors.append(
                    f"{path}: rule AST cannot reference protected raw source table '{tbl}'."
                )
                return
            cols = ALLOWED_RULE_DOMAIN_SCHEMA.get(tbl)
            if cols is None:
                errors.append(f"{path}: unknown domain table '{tbl}' in field reference.")
                return
            if col not in cols:
                errors.append(f"{path}: unknown field '{col}' on table '{tbl}'.")

    def _walk(node: Any, depth: int, path: str) -> None:
        if depth > MAX_RULE_AST_DEPTH:
            errors.append(f"{path}: AST nesting exceeds maximum depth {MAX_RULE_AST_DEPTH}.")
            return

        if isinstance(node, str):
            if _SQL_FRAGMENT_RE.search(node) or _CODE_FRAGMENT_RE.search(node):
                errors.append(f"{path}: string literal contains forbidden raw SQL or code.")
            return

        if isinstance(node, list):
            if not node:
                errors.append(f"{path}: AST list cannot be empty.")
                return
            for idx, item in enumerate(node):
                _walk(item, depth + 1, f"{path}[{idx}]")
            return

        if not isinstance(node, dict):
            return

        if not node:
            errors.append(f"{path}: AST object node cannot be empty.")
            return

        for key in node:
            key_lower = str(key).strip().lower()
            if key_lower in _FORBIDDEN_AST_KEYS:
                errors.append(
                    f"{path}.{key}: raw SQL or arbitrary code keys are strictly forbidden."
                )
            if key_lower in ("target_table", "write_table", "mutate_table"):
                tbl_val = str(node[key]).strip()
                if tbl_val in MANDATORY_PROTECTED_TABLES:
                    errors.append(
                        f"{path}.{key}: rule AST cannot target protected table '{tbl_val}'."
                    )

        if "op" in node:
            op = node["op"]
            if not isinstance(op, str) or op not in ALLOWED_RULE_AST_OPS:
                errors.append(f"{path}.op: unsupported AST operator '{op}'.")
            else:
                if op == "field_ref":
                    tbl = node.get("table")
                    col = node.get("field") or node.get("column")
                    if isinstance(tbl, str) and isinstance(col, str):
                        _validate_field_reference(f"{tbl}.{col}", path)
                    elif isinstance(node.get("path"), str):
                        _validate_field_reference(str(node["path"]), path)
                    else:
                        errors.append(f"{path}: field_ref requires 'table'/'field' or 'path'.")
                elif op in ("and", "or"):
                    args = node.get("args")
                    if not isinstance(args, list) or len(args) < 1:
                        errors.append(f"{path}: '{op}' requires non-empty 'args' list.")
                elif op == "not":
                    if "arg" not in node and "args" not in node:
                        errors.append(f"{path}: 'not' requires 'arg'.")
                elif op == "forall":
                    if not isinstance(node.get("var"), str) or not isinstance(
                        node.get("collection"), str
                    ):
                        errors.append(f"{path}: 'forall' requires 'var' and 'collection'.")
                    if "predicate" not in node:
                        errors.append(f"{path}: 'forall' requires 'predicate'.")
                elif op == "implies":
                    has_pair = "antecedent" in node and "consequent" in node
                    has_args = isinstance(node.get("args"), list) and len(node["args"]) == 2
                    if not (has_pair or has_args):
                        errors.append(
                            f"{path}: 'implies' requires 'antecedent'/'consequent' or 2 'args'."
                        )
                elif op == "sum_le":
                    limit = node.get("limit")
                    if (
                        limit is not None
                        and not is_strict_int(limit)
                        and not isinstance(limit, str)
                    ):
                        errors.append(f"{path}: 'sum_le' limit must be integer or field name.")
        elif depth == 1:
            errors.append(f"{path}: root expression_ast must specify a valid 'op'.")

        if isinstance(node.get("field"), str):
            _validate_field_reference(str(node["field"]), f"{path}.field")
        if isinstance(node.get("collection"), str):
            coll = str(node["collection"])
            if coll in MANDATORY_PROTECTED_TABLES and coll != "payments":
                errors.append(f"{path}.collection: protected raw table '{coll}' forbidden.")
            elif coll not in ALLOWED_RULE_DOMAIN_SCHEMA and coll not in ("actions", "allocations"):
                errors.append(f"{path}.collection: unknown domain collection '{coll}'.")

        for k, v in node.items():
            if isinstance(v, (dict, list, str)):
                _walk(v, depth + 1, f"{path}.{k}")

    _walk(expression_ast, 1, "expression_ast")
    return errors


_TEXT_SUM_LE_RE = re.compile(
    r"^\s*sum\(\s*([a-zA-Z_][a-zA-Z0-9_]*)(?:\[[^\]]+\])?\.([a-zA-Z_][a-zA-Z0-9_]*)\s*\)"
    r"\s*<=\s*([a-zA-Z_][a-zA-Z0-9_]*)(?:\[[^\]]+\])?\.([a-zA-Z_][a-zA-Z0-9_]*)\s*$"
)
_TEXT_CMP_RE = re.compile(
    r"^\s*([a-zA-Z_][a-zA-Z0-9_]*)(?:\[[^\]]+\])?\.([a-zA-Z_][a-zA-Z0-9_]*)"
    r"\s*(<=|>=|==|!=|<|>)\s*(.+?)\s*$"
)
_CMP_OP_MAP: dict[str, str] = {
    "<=": "le",
    ">=": "ge",
    "==": "eq",
    "!=": "neq",
    "<": "lt",
    ">": "gt",
}
_COLLECTION_TABLE_ALIAS: dict[str, str] = {
    "allocations": "payment_allocations",
    "payment_allocations": "payment_allocations",
    "orders": "orders",
    "payments": "payments",
    "review_cases": "review_cases",
    "settlement_records": "settlement_records",
    "evidence": "evidence",
}


def parse_rule_expression_text(expression_text: str) -> dict[str, Any]:
    """Compile a safe text rule expression (Figma 6.4) into a typed Rule AST dict."""
    cleaned = expression_text.strip()
    if not cleaned:
        raise ValueError("expression_text must not be empty.")
    if _SQL_FRAGMENT_RE.search(cleaned) or _CODE_FRAGMENT_RE.search(cleaned):
        raise ValueError("expression_text contains forbidden raw SQL or code fragments.")

    m_sum = _TEXT_SUM_LE_RE.match(cleaned)
    if m_sum:
        coll, field, rhs_tbl, rhs_field = m_sum.groups()
        norm_tbl = _COLLECTION_TABLE_ALIAS.get(coll, coll)
        norm_rhs = _COLLECTION_TABLE_ALIAS.get(rhs_tbl, rhs_tbl)
        return {
            "op": "sum_le",
            "collection": coll,
            "field": f"{norm_tbl}.{field}",
            "limit": f"{norm_rhs}.{rhs_field}",
        }

    m_cmp = _TEXT_CMP_RE.match(cleaned)
    if m_cmp:
        lhs_tbl, lhs_field, op_sym, rhs_raw = m_cmp.groups()
        norm_lhs = _COLLECTION_TABLE_ALIAS.get(lhs_tbl, lhs_tbl)
        rhs_val: Any
        if re.fullmatch(r"-?\d+", rhs_raw):
            rhs_val = int(rhs_raw)
        else:
            m_rhs = re.fullmatch(
                r"([a-zA-Z_][a-zA-Z0-9_]*)(?:\[[^\]]+\])?\.([a-zA-Z_][a-zA-Z0-9_]*)",
                rhs_raw,
            )
            if m_rhs:
                rt, rf = m_rhs.groups()
                rhs_val = {
                    "op": "field_ref",
                    "table": _COLLECTION_TABLE_ALIAS.get(rt, rt),
                    "field": rf,
                }
            else:
                rhs_val = rhs_raw.strip("'\"")
        return {
            "op": _CMP_OP_MAP[op_sym],
            "left": {"op": "field_ref", "table": norm_lhs, "field": lhs_field},
            "right": rhs_val,
        }

    raise ValueError(
        "Unsupported rule expression syntax; expected comparison or sum(...) <= limit."
    )
