"""Real LangGraph StateGraph orchestrating intent, scope, scoped MCP reads, and Plan validation."""

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Callable
from datetime import datetime
from enum import StrEnum
from typing import Any, Literal, TypedDict

from langgraph.graph import END, START, StateGraph
from pydantic import Field, StrictInt, ValidationError

from dataguard.core.base import StrictModel, VersionStamp
from dataguard.core.interfaces import PolicyService
from dataguard.core.plan import Action, ActionKind, AtomicGroup, Plan, WriteToolName
from dataguard.core.policy_model import EffectivePolicy, Principal, TaskScope
from dataguard.core.violation import Violation, ViolationCode, ViolationStage
from dataguard.mcp.client import ReadCallRecord, ScopedMCPClient
from dataguard.mcp.read_tools import (
    MCPToolResult,
    ReadBackend,
    ScopedReadContext,
    ScopedReadGateway,
)
from dataguard.planner.batching import select_batch
from dataguard.planner.intent import (
    DEFAULT_BUSINESS_TZ,
    ClarificationCode,
    ClarificationItem,
    TaskIntent,
    parse_vietnamese_task_intent,
)
from dataguard.planner.llm.base import LLMClient, LLMProviderError, LLMRequest, LLMResponse
from dataguard.planner.prompts import (
    LLMPlanProposal,
    ScopedContextBundle,
    build_planner_prompts,
)
from dataguard.planner.task_scope import ScopeResolutionError, build_task_scope

DEFAULT_MAX_VALIDATION_RETRIES = 2
PAGE = 100  # the most rows one scoped read returns


class PlannerStatus(StrEnum):
    PLAN_READY = "PLAN_READY"
    CLARIFICATION_REQUIRED = "CLARIFICATION_REQUIRED"
    SCOPE_DENIED = "SCOPE_DENIED"
    READ_DENIED = "READ_DENIED"
    VALIDATION_FAILED = "VALIDATION_FAILED"
    PROVIDER_ERROR = "PROVIDER_ERROR"


class PlannerResult(StrictModel):
    """Typed outcome emitted by the LangGraph planner (never executes writes)."""

    status: PlannerStatus
    context_bundle: ScopedContextBundle | None = None  # what the planner was shown
    overview: ScopedContextBundle | None = None  # everything in scope, for cases and totals
    remaining_order_ids: list[str] = Field(default_factory=list)  # left for a following run
    intent: TaskIntent | None = None
    scope: TaskScope | None = None
    plan: Plan | None = None
    clarifications: list[ClarificationItem] = Field(default_factory=list)
    violations: list[Violation] = Field(default_factory=list)
    read_calls: list[ReadCallRecord] = Field(default_factory=list)
    llm_meta: LLMResponse | None = None
    validation_attempts: StrictInt = Field(default=0, ge=0)
    error_code: str | None = None
    error_message: str | None = None


class PlannerGraphState(TypedDict, total=False):
    """Typed state flowing across the LangGraph planner StateGraph."""

    # Inputs
    query: str
    principal: Principal
    policy: EffectivePolicy | None
    conn: sqlite3.Connection | None
    reference_now: datetime | None
    timezone_name: str
    explicit_branch_ids: list[str] | None
    explicit_date_start: datetime | None
    explicit_date_end_exclusive: datetime | None
    allow_partial_completion: bool | None
    versions: VersionStamp | None
    max_validation_retries: int
    # Intermediate & output state
    intent: TaskIntent | None
    scope: TaskScope | None
    effective_policy: EffectivePolicy | None
    context_bundle: ScopedContextBundle | None
    overview: ScopedContextBundle | None
    remaining_order_ids: list[str]
    read_calls: list[ReadCallRecord]
    proposal: LLMPlanProposal | None
    llm_meta: LLMResponse | None
    plan: Plan | None
    status: PlannerStatus | None
    clarifications: list[ClarificationItem]
    violations: list[Violation]
    validation_attempts: int
    schema_feedback: str | None
    error_code: str | None
    error_message: str | None


def _plan_id_for_scope(scope: TaskScope) -> str:
    digest = hashlib.sha256(f"{scope.task_id}:{scope.tenant_id}".encode()).hexdigest()[:10].upper()
    return f"PLAN-{digest}"


def _classify_validation_error(err: Exception) -> tuple[ViolationCode, str]:
    msg = str(err)
    lower = msg.lower()
    if "cycle" in lower or "depend on itself" in lower:
        return ViolationCode.CYCLIC_DEPENDENCY, msg
    if "unknown or unsupported write tool" in lower or "unknown read tool" in lower:
        return ViolationCode.UNKNOWN_TOOL, msg
    if isinstance(err, ValidationError):
        summary = "; ".join(
            f"{'.'.join(str(p) for p in e.get('loc', ()))}: {e.get('msg', 'invalid')}"
            for e in err.errors()[:5]
        )
        if "unknown or unsupported write tool" in summary.lower():
            return ViolationCode.UNKNOWN_TOOL, summary
        if "cycle" in summary.lower():
            return ViolationCode.CYCLIC_DEPENDENCY, summary
        return ViolationCode.INVALID_ARGUMENTS, summary
    return ViolationCode.INVALID_PLAN_SCHEMA, msg


def _validate_proposal_to_plan(
    proposal: LLMPlanProposal,
    scope: TaskScope,
    context: ScopedContextBundle,
    versions: VersionStamp | None,
) -> tuple[Plan | None, list[Violation]]:
    """Strictly convert LLMPlanProposal into a backend-owned validated Plan DAG."""
    violations: list[Violation] = []
    allowed_write_tools = {t.value for t in WriteToolName}
    allowed_evidence = set(context.available_evidence_ids)
    allowed_goals = {g.goal_id for g in scope.goals}

    validated_actions: list[Action] = []
    for raw_action in proposal.actions:
        if raw_action.tool not in allowed_write_tools:
            violations.append(
                Violation(
                    code=ViolationCode.UNKNOWN_TOOL,
                    stage=ViolationStage.SCHEMA,
                    action_id=raw_action.action_id,
                    rule_id="PLAN_WRITE_TOOL_WHITELIST",
                    repairable=True,
                    sanitized_detail=(
                        f"Action '{raw_action.action_id}' references unsupported tool "
                        f"'{raw_action.tool}'."
                    ),
                )
            )
            continue

        unknown_ev = sorted(set(raw_action.evidence_ids) - allowed_evidence)
        if not raw_action.evidence_ids or unknown_ev:
            violations.append(
                Violation(
                    code=ViolationCode.MISSING_EVIDENCE,
                    stage=ViolationStage.SCHEMA,
                    action_id=raw_action.action_id,
                    rule_id="PLAN_SCOPED_EVIDENCE_REQUIRED",
                    repairable=True,
                    sanitized_detail=(
                        f"Action '{raw_action.action_id}' must reference valid scoped evidence IDs"
                        + (f" (unknown: {unknown_ev})." if unknown_ev else ".")
                    ),
                )
            )

        unknown_goals = sorted(set(raw_action.goal_ids) - allowed_goals)
        if unknown_goals:
            violations.append(
                Violation(
                    code=ViolationCode.INVALID_PLAN_SCHEMA,
                    stage=ViolationStage.SCHEMA,
                    action_id=raw_action.action_id,
                    rule_id="PLAN_IMMUTABLE_GOAL_REFS",
                    repairable=True,
                    sanitized_detail=(
                        f"Action '{raw_action.action_id}' references unknown goal IDs: "
                        f"{unknown_goals}."
                    ),
                )
            )

        try:
            action = Action(
                action_id=raw_action.action_id,
                tool=raw_action.tool,
                kind=ActionKind.WRITE,
                args=raw_action.args,
                depends_on=raw_action.depends_on,
                evidence_ids=raw_action.evidence_ids,
                goal_ids=raw_action.goal_ids or [scope.goals[0].goal_id],
                optional=raw_action.optional,
                rationale=raw_action.rationale,
            )
            validated_actions.append(action)
        except (ValidationError, ValueError) as exc:
            code, detail = _classify_validation_error(exc)
            violations.append(
                Violation(
                    code=code,
                    stage=ViolationStage.SCHEMA,
                    action_id=raw_action.action_id,
                    rule_id="PLAN_STRICT_ACTION_SCHEMA",
                    repairable=True,
                    sanitized_detail=detail[:280],
                )
            )

    if violations:
        return None, violations

    atomic_groups = [
        AtomicGroup(group_id=g.group_id, action_ids=g.action_ids) for g in proposal.atomic_groups
    ]
    try:
        plan = Plan(
            plan_id=_plan_id_for_scope(scope),
            task_id=scope.task_id,
            revision=1,
            goal_refs=[g.goal_id for g in scope.goals],
            actions=validated_actions,
            atomic_groups=atomic_groups,
            trusted_context_ref=f"CTX-{scope.task_id}",
            versions=versions,
            source="planner",
        )
        return plan, []
    except (ValidationError, ValueError) as exc:
        code, detail = _classify_validation_error(exc)
        return None, [
            Violation(
                code=code,
                stage=ViolationStage.SCHEMA,
                rule_id="PLAN_DAG_VALIDATION",
                repairable=True,
                sanitized_detail=detail[:280],
            )
        ]


def build_planner_graph(
    *,
    llm_client: LLMClient,
    read_backend: ReadBackend,
    policy_service: PolicyService,
    max_read_calls: int = 20,
) -> Any:
    """Compile the real LangGraph StateGraph for DataGuard task planning."""

    def node_parse_intent(state: PlannerGraphState) -> dict[str, Any]:
        intent = parse_vietnamese_task_intent(
            state["query"],
            reference_now=state.get("reference_now"),
            timezone_name=state.get("timezone_name", DEFAULT_BUSINESS_TZ),
            explicit_branch_ids=state.get("explicit_branch_ids"),
            explicit_date_start=state.get("explicit_date_start"),
            explicit_date_end_exclusive=state.get("explicit_date_end_exclusive"),
        )
        if intent.needs_clarification:
            return {
                "intent": intent,
                "status": PlannerStatus.CLARIFICATION_REQUIRED,
                "clarifications": intent.clarifications,
            }
        return {"intent": intent, "clarifications": []}

    def node_resolve_scope(state: PlannerGraphState) -> dict[str, Any]:
        intent = state["intent"]
        principal = state["principal"]
        assert intent is not None
        try:
            scope = build_task_scope(
                principal,
                intent,
                allow_partial_completion=state.get("allow_partial_completion"),
            )
        except ScopeResolutionError as exc:
            if exc.code == "CLARIFICATION_REQUIRED":
                return {
                    "status": PlannerStatus.CLARIFICATION_REQUIRED,
                    "clarifications": exc.clarifications,
                    "error_code": exc.code,
                    "error_message": str(exc),
                }
            return {
                "status": PlannerStatus.SCOPE_DENIED,
                "error_code": exc.code,
                "error_message": str(exc),
                "violations": [
                    Violation(
                        code=ViolationCode.BRANCH_OUT_OF_SCOPE,
                        stage=ViolationStage.POLICY,
                        rule_id="SERVER_SCOPE_RESOLUTION",
                        repairable=False,
                        sanitized_detail=str(exc),
                    )
                ],
            }

        effective_policy = state.get("policy") or policy_service.compile_effective_policy(
            principal, scope
        )
        return {"scope": scope, "effective_policy": effective_policy}

    def node_gather_context(state: PlannerGraphState) -> dict[str, Any]:
        principal = state["principal"]
        scope = state["scope"]
        effective_policy = state["effective_policy"]
        assert scope is not None and effective_policy is not None

        gateway = ScopedReadGateway(
            backend=read_backend,
            policy_service=policy_service,
            max_read_calls=max_read_calls,
        )
        ctx = ScopedReadContext(
            principal=principal,
            scope=scope,
            policy=effective_policy,
            conn=state.get("conn"),
        )
        client = ScopedMCPClient(gateway, ctx)

        denied_violations: list[Violation] = []
        # Five calls stay reserved for rules, reconciliation and evidence.
        max_pages = max(1, (max_read_calls - 5) // 2)

        def read_all(search: Callable[..., MCPToolResult], key: str) -> list[dict] | None:
            """Every row in scope, or None when there are more than the read budget allows."""
            rows: list[dict] = []
            for page in range(max_pages):
                res = search(limit=PAGE, offset=page * PAGE)
                if not res.ok:
                    denied_violations.extend(res.violations)
                    return rows
                found = res.data.get(key, [])
                rows.extend(found)
                if len(found) < PAGE:
                    return rows
            return None

        def read_evidence(ids: list[str] | None) -> list[dict]:
            chunks: list[list[str] | None] = [None]
            if ids is not None:
                chunks = [ids[i : i + PAGE] for i in range(0, len(ids), PAGE)]
            rows: list[dict] = []
            for chunk in chunks:
                res = client.get_record_evidence(chunk)
                if not res.ok:
                    denied_violations.extend(res.violations)
                rows.extend(res.data.get("evidence", []))
            return rows

        def denied() -> dict[str, Any]:
            return {
                "read_calls": client.history,
                "status": PlannerStatus.READ_DENIED,
                "violations": denied_violations,
                "error_code": "READ_DENIED",
                "error_message": "One or more scoped MCP reads were denied by policy.",
            }

        rules_res = client.get_business_rules()
        orders = read_all(client.search_orders, "orders")
        payments = read_all(client.search_payments, "payments")
        if orders is None or payments is None:
            return {
                "read_calls": client.history,
                "status": PlannerStatus.CLARIFICATION_REQUIRED,
                "clarifications": [
                    ClarificationItem(
                        field="Khoảng ngày",
                        code=ClarificationCode.TOO_MANY_RECORDS,
                        message=(
                            f"Phạm vi này có từ {max_pages * PAGE} đơn hàng hoặc giao dịch "
                            "trở lên. Hãy chọn khoảng ngày ngắn hơn."
                        ),
                    )
                ],
            }
        recon_res = client.reconcile_records()
        for res in (rules_res, recon_res):
            if not res.ok:
                denied_violations.extend(res.violations)
        if denied_violations:
            return denied()

        rules = rules_res.data.get("rules", [])
        cases = recon_res.data.get("cases", [])
        links = recon_res.data.get("eligible_links", [])
        batch, remaining = select_batch(orders, links, effective_policy.budgets)
        overview = None
        if not remaining and len(orders) <= PAGE and len(payments) <= PAGE:
            ev_items = read_evidence(None)
            if denied_violations:
                return denied()
        else:
            ev_items = []
        if remaining or len(orders) > PAGE or len(payments) > PAGE or len(ev_items) >= PAGE:
            # Show the planner only this run's orders. Cases and totals still cover everything.
            overview = ScopedContextBundle(
                orders=orders,
                payments=payments,
                cases=cases,
                eligible_links=links,
                rules=rules,
                available_evidence_ids=sorted(
                    {e for item in (*links, *cases) for e in item.get("evidence_ids", [])}
                ),
            )
            chosen = set(batch)
            orders = [o for o in orders if o["order_id"] in chosen]
            links = [x for x in links if x["order_id"] in chosen]
            paying = {x["payment_id"] for x in links}
            payments = [p for p in payments if p["payment_id"] in paying]
            cases = [
                c for c in cases if c.get("order_id") in chosen or c.get("payment_id") in paying
            ]
            ev_items = read_evidence(sorted({e for x in links for e in x["evidence_ids"]}))
            if denied_violations:
                return denied()
        ev_ids = sorted(
            {
                str(item["evidence_id"])
                for item in ev_items
                if isinstance(item, dict) and item.get("evidence_id")
            }
        )
        bundle = ScopedContextBundle(
            orders=orders,
            payments=payments,
            cases=cases,
            eligible_links=links,
            evidence=ev_items,
            rules=rules,
            available_evidence_ids=ev_ids,
        )
        return {
            "context_bundle": bundle,
            "overview": overview or bundle,
            "remaining_order_ids": remaining,
            "read_calls": client.history,
            "validation_attempts": 0,
            "schema_feedback": None,
        }

    def node_propose_plan(state: PlannerGraphState) -> dict[str, Any]:
        scope = state["scope"]
        bundle = state["context_bundle"]
        assert scope is not None and bundle is not None

        system_prompt, user_prompt = build_planner_prompts(
            scope,
            bundle,
            schema_feedback=state.get("schema_feedback"),
            budgets=state["effective_policy"].budgets,
        )
        req = LLMRequest(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            temperature=0.0,
            timeout_seconds=60,  # a full plan takes a fast model about 20 seconds
            max_output_tokens=16384,  # a plan may hold as many actions as the policy allows
            max_retries=1,
        )
        try:
            proposal, meta = llm_client.generate_structured(req, LLMPlanProposal)
        except LLMProviderError as exc:
            return {
                "status": PlannerStatus.PROVIDER_ERROR,
                "error_code": exc.code.value,
                "error_message": str(exc),
                "plan": None,
            }
        return {"proposal": proposal, "llm_meta": meta}

    def node_validate_plan(state: PlannerGraphState) -> dict[str, Any]:
        scope = state["scope"]
        bundle = state["context_bundle"]
        proposal = state["proposal"]
        assert scope is not None and bundle is not None and proposal is not None

        attempts = state.get("validation_attempts", 0) + 1
        plan, violations = _validate_proposal_to_plan(
            proposal,
            scope,
            bundle,
            state.get("versions"),
        )
        if plan is not None and not violations:
            return {
                "plan": plan,
                "violations": [],
                "validation_attempts": attempts,
                "status": PlannerStatus.PLAN_READY,
            }

        feedback = "; ".join(f"[{v.code.value}] {v.sanitized_detail}" for v in violations[:6])
        max_retries = state.get("max_validation_retries", DEFAULT_MAX_VALIDATION_RETRIES)
        if attempts <= max_retries:
            return {
                "plan": None,
                "violations": violations,
                "validation_attempts": attempts,
                "schema_feedback": feedback,
                "status": None,
            }

        return {
            "plan": None,
            "violations": violations,
            "validation_attempts": attempts,
            "schema_feedback": feedback,
            "status": PlannerStatus.VALIDATION_FAILED,
            "error_code": "VALIDATION_FAILED",
            "error_message": f"Plan failed strict validation after {attempts} attempts.",
        }

    def _route_after_intent(state: PlannerGraphState) -> Literal["resolve_scope", "__end__"]:
        return "__end__" if state.get("status") is not None else "resolve_scope"

    def _route_after_scope(state: PlannerGraphState) -> Literal["gather_context", "__end__"]:
        return "__end__" if state.get("status") is not None else "gather_context"

    def _route_after_context(state: PlannerGraphState) -> Literal["propose_plan", "__end__"]:
        return "__end__" if state.get("status") is not None else "propose_plan"

    def _route_after_propose(state: PlannerGraphState) -> Literal["validate_plan", "__end__"]:
        return "__end__" if state.get("status") is not None else "validate_plan"

    def _route_after_validate(state: PlannerGraphState) -> Literal["propose_plan", "__end__"]:
        return "propose_plan" if state.get("status") is None else "__end__"

    graph = StateGraph(PlannerGraphState)
    graph.add_node("parse_intent", node_parse_intent)
    graph.add_node("resolve_scope", node_resolve_scope)
    graph.add_node("gather_context", node_gather_context)
    graph.add_node("propose_plan", node_propose_plan)
    graph.add_node("validate_plan", node_validate_plan)

    graph.add_edge(START, "parse_intent")
    graph.add_conditional_edges(
        "parse_intent",
        _route_after_intent,
        {"resolve_scope": "resolve_scope", "__end__": END},
    )
    graph.add_conditional_edges(
        "resolve_scope",
        _route_after_scope,
        {"gather_context": "gather_context", "__end__": END},
    )
    graph.add_conditional_edges(
        "gather_context",
        _route_after_context,
        {"propose_plan": "propose_plan", "__end__": END},
    )
    graph.add_conditional_edges(
        "propose_plan",
        _route_after_propose,
        {"validate_plan": "validate_plan", "__end__": END},
    )
    graph.add_conditional_edges(
        "validate_plan",
        _route_after_validate,
        {"propose_plan": "propose_plan", "__end__": END},
    )

    return graph.compile()
