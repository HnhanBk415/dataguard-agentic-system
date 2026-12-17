"""Pre-commit state drift, version pinning, and authority revalidator (BE-06B)."""

from __future__ import annotations

import json
import re
import sqlite3
from typing import TYPE_CHECKING, Any

from pydantic import Field, StrictInt

from dataguard.core.base import StrictModel, sha256_canonical
from dataguard.core.execution import ApprovalDecision, ApprovalPackage
from dataguard.core.interfaces import PolicyService
from dataguard.core.plan import Plan
from dataguard.core.policy_model import EffectivePolicy, Principal, Role, TaskScope
from dataguard.core.settings import AppSettings
from dataguard.core.simulation import ReadDependency, SimulationResult
from dataguard.core.violation import Violation, ViolationCode, ViolationStage
from dataguard.db.connection import get_db_identity
from dataguard.policy.dsl import load_business_rules_registry

if TYPE_CHECKING:
    from dataguard.identity.session import SessionManager

DOMAIN_TABLE_PRIMARY_KEYS: dict[str, str] = {
    "orders": "order_id",
    "payments": "payment_id",
    "payment_allocations": "allocation_id",
    "settlement_records": "settlement_id",
    "evidence": "evidence_id",
    "review_cases": "case_id",
    "payment_source_links": "link_id",
    "source_records": "source_record_id",
    "branches": "branch_id",
    "imports": "import_id",
    "mapping_versions": "mapping_version_id",
    "evidence_edges": "edge_id",
}

_IN_CLAUSE_RE = re.compile(
    r"^([A-Za-z_][A-Za-z0-9_]*)\s+IN\s*\((.*)\)$",
    re.IGNORECASE | re.DOTALL,
)
_CMP_CLAUSE_RE = re.compile(
    r"^([A-Za-z_][A-Za-z0-9_]*)\s*(<=|>=|!=|=|<|>)\s*(.+)$",
    re.DOTALL,
)
_CLAUSE_SPLIT_RE = re.compile(r"\s*;\s*|\s*&\s*|\s+AND\s+", re.IGNORECASE)


class DriftCheckResult(StrictModel):
    """Structured result of pre-commit state drift and live authority revalidation."""

    drifted: bool
    reasons: list[str] = Field(default_factory=list)
    violations: list[Violation] = Field(default_factory=list)
    authority_revoked: bool = False
    authority_error: str | None = None
    current_data_version: StrictInt | None = None
    current_policy: EffectivePolicy | None = None
    current_requester: Principal | None = None
    current_approver: Principal | None = None
    current_actor: Principal | None = None


def _strip_quotes(raw_val: str) -> Any:
    text = raw_val.strip()
    if len(text) >= 2 and (
        (text[0] == "'" and text[-1] == "'") or (text[0] == '"' and text[-1] == '"')
    ):
        return text[1:-1]
    if re.fullmatch(r"-?\d+", text):
        return int(text)
    return text


def _build_json_predicate(
    payload: dict[str, Any],
    *,
    table: str,
    valid_columns: set[str],
) -> tuple[str, list[Any]]:
    if "table" in payload and payload["table"] != table:
        raise ValueError(
            f"JSON predicate table '{payload['table']}' does not match '{table}'."
        )
    raw_filters = payload.get("filters")
    if isinstance(raw_filters, dict):
        filters = raw_filters
    else:
        filters = {k: v for k, v in payload.items() if k != "table"}

    clauses: list[str] = []
    params: list[Any] = []
    for col in sorted(filters):
        if col not in valid_columns:
            raise ValueError(f"Unsupported column '{col}' in predicate for table '{table}'.")
        val = filters[col]
        if isinstance(val, list):
            if not val:
                clauses.append("1 = 0")
            else:
                placeholders = ", ".join("?" for _ in val)
                clauses.append(f'"{col}" IN ({placeholders})')
                params.extend(val)
        elif val is None:
            clauses.append(f'"{col}" IS NULL')
        else:
            clauses.append(f'"{col}" = ?')
            params.append(val)

    if not clauses:
        return "", []
    return " AND ".join(clauses), params


def _parse_predicate_sql(
    predicate_key: str,
    *,
    table: str,
    valid_columns: set[str],
) -> tuple[bool, str, list[Any]]:
    """Parse structured ReadDependency predicate_key into parameterized SQL WHERE clause.

    Returns (parsed_as_structured, where_sql, params).
    """
    key = predicate_key.strip()
    prefix = f"{table}:"
    if key.startswith(prefix):
        key = key[len(prefix) :].strip()

    if key in ("", "*", "all", "ALL"):
        return True, "", []

    if key.startswith("{"):
        parsed_json = json.loads(key)
        if not isinstance(parsed_json, dict):
            raise ValueError(f"Predicate JSON for '{table}' must be an object.")
        where_sql, params = _build_json_predicate(
            parsed_json,
            table=table,
            valid_columns=valid_columns,
        )
        return True, where_sql, params

    parts = [p.strip() for p in _CLAUSE_SPLIT_RE.split(key) if p.strip()]
    if not parts:
        return True, "", []

    clauses: list[str] = []
    params: list[Any] = []
    for part in parts:
        in_match = _IN_CLAUSE_RE.match(part)
        if in_match:
            col = in_match.group(1)
            if col not in valid_columns:
                return False, "", []
            raw_items = [item.strip() for item in in_match.group(2).split(",") if item.strip()]
            if not raw_items:
                clauses.append("1 = 0")
            else:
                items = [_strip_quotes(item) for item in raw_items]
                placeholders = ", ".join("?" for _ in items)
                clauses.append(f'"{col}" IN ({placeholders})')
                params.extend(items)
            continue

        cmp_match = _CMP_CLAUSE_RE.match(part)
        if cmp_match:
            col, op, raw_val = cmp_match.groups()
            if col not in valid_columns:
                return False, "", []
            val = _strip_quotes(raw_val)
            if val is None or (isinstance(val, str) and val.upper() == "NULL"):
                clauses.append(f'"{col}" IS NULL' if op == "=" else f'"{col}" IS NOT NULL')
            else:
                clauses.append(f'"{col}" {op} ?')
                params.append(val)
            continue

        return False, "", []

    return True, " AND ".join(clauses), params


def compute_read_dependency_fingerprint(
    conn: sqlite3.Connection,
    dep: ReadDependency,
) -> tuple[int, list[str], str]:
    """Recompute deterministic (row_count, sorted_record_ids, sha256) for a ReadDependency."""
    pk_col = DOMAIN_TABLE_PRIMARY_KEYS.get(dep.table)
    if pk_col is None:
        raise ValueError(f"Unsupported domain table in ReadDependency: {dep.table!r}")

    table_info = conn.execute(f'PRAGMA table_info("{dep.table}")').fetchall()
    if not table_info:
        raise ValueError(f"Domain table '{dep.table}' does not exist in database.")
    valid_columns = {str(col["name"]) for col in table_info}

    parsed, where_sql, params = _parse_predicate_sql(
        dep.predicate_key,
        table=dep.table,
        valid_columns=valid_columns,
    )

    if parsed:
        where_clause = f" WHERE {where_sql}" if where_sql else ""
        sql = f'SELECT * FROM "{dep.table}"{where_clause} ORDER BY "{pk_col}" ASC'
        rows = conn.execute(sql, params).fetchall()
    elif dep.record_ids:
        placeholders = ", ".join("?" for _ in dep.record_ids)
        sql = (
            f'SELECT * FROM "{dep.table}" '
            f'WHERE "{pk_col}" IN ({placeholders}) ORDER BY "{pk_col}" ASC'
        )
        rows = conn.execute(sql, list(dep.record_ids)).fetchall()
    else:
        sql = f'SELECT * FROM "{dep.table}" ORDER BY "{pk_col}" ASC'
        rows = conn.execute(sql).fetchall()

    row_dicts = sorted((dict(row) for row in rows), key=lambda item: str(item[pk_col]))
    record_ids = [str(item[pk_col]) for item in row_dicts]
    fingerprint = sha256_canonical(row_dicts)
    return len(row_dicts), record_ids, fingerprint


def _drift_violation(
    *,
    rule_id: str,
    detail: str,
    resource_keys: list[str] | None = None,
    evidence_ids: list[str] | None = None,
) -> Violation:
    return Violation(
        code=ViolationCode.STATE_DRIFT_DETECTED,
        stage=ViolationStage.COMMIT,
        rule_id=rule_id,
        resource_keys=resource_keys or [],
        repairable=False,
        allowed_repair_ops=[],
        sanitized_detail=detail,
        evidence_ids=evidence_ids or [],
    )


def _check_live_authorities(
    *,
    package: ApprovalPackage,
    decision: ApprovalDecision,
    scope: TaskScope,
    actor: Principal,
    session_manager: SessionManager,
) -> tuple[bool, str | None, Principal | None, Principal | None, Principal | None]:
    from dataguard.identity.session import AuthenticationError

    pkg_branches = set(package.branch_ids)

    try:
        current_requester = session_manager.resolve_current_principal(package.requester_id)
    except AuthenticationError as exc:
        msg = f"Requester '{package.requester_id}' authority unavailable: {exc}"
        return True, msg, None, None, None

    if (
        current_requester.tenant_id != package.tenant_id
        or current_requester.tenant_id != scope.tenant_id
        or not pkg_branches.issubset(set(current_requester.branch_ids))
        or not ({Role.REQUESTER, Role.ADMIN} & set(current_requester.roles))
    ):
        return (
            True,
            f"Requester '{package.requester_id}' no longer holds scope authority for commit.",
            None,
            None,
            None,
        )

    try:
        current_approver = session_manager.resolve_current_principal(decision.approver_id)
    except AuthenticationError as exc:
        return (
            True,
            f"Approver '{decision.approver_id}' authority unavailable: {exc}",
            current_requester,
            None,
            None,
        )

    if (
        current_approver.tenant_id != package.tenant_id
        or Role.APPROVER not in current_approver.roles
        or current_approver.user_id == package.requester_id
        or not pkg_branches.issubset(set(current_approver.branch_ids))
    ):
        return (
            True,
            f"Approver '{decision.approver_id}' no longer holds approver scope authority.",
            current_requester,
            current_approver,
            None,
        )

    if current_approver.permission_version != decision.approver_permission_version:
        return (
            True,
            (
                f"Approver '{decision.approver_id}' permission_version changed "
                f"({decision.approver_permission_version} -> "
                f"{current_approver.permission_version}); re-approval required."
            ),
            current_requester,
            current_approver,
            None,
        )

    try:
        current_actor = session_manager.resolve_current_principal(actor.user_id)
    except AuthenticationError as exc:
        return (
            True,
            f"Commit actor '{actor.user_id}' authority unavailable: {exc}",
            current_requester,
            current_approver,
            None,
        )

    if (
        current_actor.tenant_id != package.tenant_id
        or current_actor.permission_version != actor.permission_version
        or not pkg_branches.issubset(set(current_actor.branch_ids))
        or not ({Role.REQUESTER, Role.APPROVER, Role.ADMIN} & set(current_actor.roles))
    ):
        return (
            True,
            f"Commit actor '{actor.user_id}' lacks active branch or role authority.",
            current_requester,
            current_approver,
            current_actor,
        )

    return False, None, current_requester, current_approver, current_actor


def _check_evidence_freshness(
    conn: sqlite3.Connection,
    *,
    plan: Plan,
    package: ApprovalPackage,
    scope: TaskScope,
) -> tuple[list[str], list[Violation]]:
    ev_ids = sorted({eid for action in plan.actions for eid in action.evidence_ids if eid})
    if not ev_ids:
        return [], []

    table_exists = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'evidence'"
    ).fetchone()
    if table_exists is None:
        msg = "Evidence table missing from database during pre-commit revalidation."
        return [msg], [_drift_violation(rule_id="drift-evidence-missing-table", detail=msg)]

    placeholders = ", ".join("?" for _ in ev_ids)
    rows = conn.execute(
        f"SELECT evidence_id, tenant_id, branch_scope_json, eligibility, revoked, "
        f"evidence_version FROM evidence WHERE evidence_id IN ({placeholders})",
        ev_ids,
    ).fetchall()
    by_id = {str(r["evidence_id"]): r for r in rows}

    reasons: list[str] = []
    violations: list[Violation] = []
    scope_branches = set(scope.branch_ids)

    for eid in ev_ids:
        row = by_id.get(eid)
        if row is None:
            msg = f"Referenced evidence '{eid}' no longer exists."
            reasons.append(msg)
            violations.append(
                _drift_violation(
                    rule_id="drift-evidence-missing",
                    detail=msg,
                    resource_keys=[f"evidence:{eid}"],
                    evidence_ids=[eid],
                )
            )
            continue

        ev_branches = set(json.loads(str(row["branch_scope_json"])))
        if str(row["tenant_id"]) != scope.tenant_id or not ev_branches.issubset(scope_branches):
            msg = f"Evidence '{eid}' moved outside authorized scope."
            reasons.append(msg)
            violations.append(
                _drift_violation(
                    rule_id="drift-evidence-scope",
                    detail=msg,
                    resource_keys=[f"evidence:{eid}"],
                    evidence_ids=[eid],
                )
            )
            continue

        if int(row["revoked"]) == 1 or str(row["eligibility"]) in ("REVOKED", "INELIGIBLE"):
            msg = f"Evidence '{eid}' was revoked or marked {row['eligibility']} after approval."
            reasons.append(msg)
            violations.append(
                _drift_violation(
                    rule_id="drift-evidence-revoked",
                    detail=msg,
                    resource_keys=[f"evidence:{eid}"],
                    evidence_ids=[eid],
                )
            )
            continue

        ev_ver = int(row["evidence_version"])
        if ev_ver > package.versions.evidence_version:
            msg = (
                f"Evidence '{eid}' version increased "
                f"({package.versions.evidence_version} -> {ev_ver})."
            )
            reasons.append(msg)
            violations.append(
                _drift_violation(
                    rule_id="drift-evidence-version",
                    detail=msg,
                    resource_keys=[f"evidence:{eid}"],
                    evidence_ids=[eid],
                )
            )

    return reasons, violations


def revalidate_before_commit(
    conn: sqlite3.Connection,
    *,
    package: ApprovalPackage,
    decision: ApprovalDecision,
    plan: Plan,
    scope: TaskScope,
    simulation: SimulationResult,
    actor: Principal,
    policy_service: PolicyService,
    session_manager: SessionManager,
    settings: AppSettings,
) -> DriftCheckResult:
    """Revalidate authority, DB version, policy/rules pinning, evidence, and read deps.

    Intended to execute strictly inside an active BEGIN IMMEDIATE transaction with
    zero network or LLM calls.
    """
    revoked, auth_err, req_p, app_p, act_p = _check_live_authorities(
        package=package,
        decision=decision,
        scope=scope,
        actor=actor,
        session_manager=session_manager,
    )
    if revoked or req_p is None or app_p is None or act_p is None:
        detail = auth_err or "Live authority verification failed prior to commit."
        return DriftCheckResult(
            drifted=False,
            authority_revoked=True,
            authority_error=detail,
            reasons=[detail],
            violations=[
                Violation(
                    code=ViolationCode.UNAUTHORIZED_TOOL,
                    stage=ViolationStage.COMMIT,
                    rule_id="authority-revoked-before-commit",
                    resource_keys=[package.run_id],
                    repairable=False,
                    allowed_repair_ops=[],
                    sanitized_detail=detail,
                    evidence_ids=[],
                )
            ],
            current_requester=req_p,
            current_approver=app_p,
            current_actor=act_p,
        )

    reasons: list[str] = []
    violations: list[Violation] = []

    # 1. Database identity & global data_version / schema_version
    identity = get_db_identity(conn)
    current_data_version = int(identity["data_version"])
    if str(identity["db_id"]) != package.db_identity:
        msg = (
            f"Database identity mismatch (expected {package.db_identity}, "
            f"got {identity['db_id']})."
        )
        reasons.append(msg)
        violations.append(
            _drift_violation(
                rule_id="drift-db-identity",
                detail=msg,
                resource_keys=["system_state"],
            )
        )
    if current_data_version != package.versions.data_version:
        msg = (
            f"Database data_version drifted ({package.versions.data_version} -> "
            f"{current_data_version})."
        )
        reasons.append(msg)
        violations.append(
            _drift_violation(
                rule_id="drift-data-version",
                detail=msg,
                resource_keys=["system_state"],
            )
        )
    if str(identity["schema_version"]) != package.versions.schema_version:
        msg = (
            f"Schema version drifted ({package.versions.schema_version} -> "
            f"{identity['schema_version']})."
        )
        reasons.append(msg)
        violations.append(
            _drift_violation(
                rule_id="drift-schema-version",
                detail=msg,
                resource_keys=["system_state"],
            )
        )

    # 2. Policy & business rules version pinning
    current_policy = policy_service.compile_effective_policy(req_p, scope)
    expected_policy_pin = f"v{current_policy.version}:{current_policy.policy_hash[:12]}"
    pkg_policy_ver = package.versions.policy_version
    policy_matches = (
        expected_policy_pin == pkg_policy_ver
        if ":" in pkg_policy_ver
        else f"v{current_policy.version}" == pkg_policy_ver
    )
    if not policy_matches:
        msg = (
            f"EffectivePolicy changed since simulation (expected {pkg_policy_ver}, "
            f"current {expected_policy_pin})."
        )
        reasons.append(msg)
        violations.append(
            _drift_violation(
                rule_id="drift-policy-version",
                detail=msg,
                resource_keys=[current_policy.policy_id],
            )
        )

    current_rules = load_business_rules_registry(settings)
    if current_rules.rule_version_str != package.versions.rule_version:
        msg = (
            f"Business rules version changed ({package.versions.rule_version} -> "
            f"{current_rules.rule_version_str})."
        )
        reasons.append(msg)
        violations.append(
            _drift_violation(
                rule_id="drift-rules-version",
                detail=msg,
                resource_keys=["business_rules"],
            )
        )

    # 3. Evidence freshness & non-revocation
    ev_reasons, ev_violations = _check_evidence_freshness(
        conn,
        plan=plan,
        package=package,
        scope=scope,
    )
    reasons.extend(ev_reasons)
    violations.extend(ev_violations)

    # 4. Read dependencies & phantom row / fingerprint check
    be3_deps: list[ReadDependency] = []
    other_deps: list[ReadDependency] = []
    for dep in simulation.read_dependencies:
        if dep.predicate_key == "system_state:global_version" or ":tenant=" in dep.predicate_key:
            be3_deps.append(dep)
        else:
            other_deps.append(dep)

    if be3_deps:
        try:
            from dataguard.simulation.diff import revalidate_read_dependencies
        except ImportError:
            other_deps.extend(be3_deps)
            be3_deps = []
        else:
            report = revalidate_read_dependencies(
                conn,
                scope.tenant_id,
                scope,
                simulation.resource_footprints,
                be3_deps,
                expected_data_version=None,
            )
            for item in report.items:
                reasons.append(item.detail)
                violations.append(
                    _drift_violation(
                        rule_id=f"drift-{item.kind.lower().replace('_', '-')}",
                        detail=item.detail,
                        resource_keys=[f"{item.table}:{item.predicate_key}"],
                    )
                )

    for dep in other_deps:
        try:
            current_count, current_ids, current_fp = compute_read_dependency_fingerprint(conn, dep)
        except ValueError as exc:
            msg = f"ReadDependency '{dep.table}:{dep.predicate_key}' invalid: {exc}"
            reasons.append(msg)
            violations.append(
                _drift_violation(
                    rule_id="drift-read-dep-invalid",
                    detail=msg,
                    resource_keys=[f"{dep.table}:{dep.predicate_key}"],
                )
            )
            continue

        if (
            current_count != dep.row_count
            or sorted(current_ids) != sorted(dep.record_ids)
            or current_fp != dep.fingerprint
        ):
            msg = (
                f"ReadDependency drifted on '{dep.table}' ({dep.predicate_key}): "
                f"rows {dep.row_count} -> {current_count}."
            )
            reasons.append(msg)
            violations.append(
                _drift_violation(
                    rule_id="drift-read-dependency",
                    detail=msg,
                    resource_keys=[f"{dep.table}:{dep.predicate_key}"],
                )
            )

    return DriftCheckResult(
        drifted=bool(reasons),
        reasons=reasons,
        violations=violations,
        authority_revoked=False,
        authority_error=None,
        current_data_version=current_data_version,
        current_policy=current_policy,
        current_requester=req_p,
        current_approver=app_p,
        current_actor=act_p,
    )
