"""High-level PlannerAgent facade backed by the compiled LangGraph StateGraph."""

from __future__ import annotations

import sqlite3
from datetime import datetime
from typing import Any

from dataguard.core.base import VersionStamp
from dataguard.core.interfaces import PolicyService
from dataguard.core.policy_model import EffectivePolicy, Principal
from dataguard.mcp.read_tools import DEFAULT_MAX_READ_CALLS, ReadBackend
from dataguard.planner.graph import (
    DEFAULT_MAX_VALIDATION_RETRIES,
    PlannerGraphState,
    PlannerResult,
    PlannerStatus,
    build_planner_graph,
)
from dataguard.planner.intent import DEFAULT_BUSINESS_TZ
from dataguard.planner.llm.base import LLMClient


class PlannerAgent:
    """Turns a Vietnamese natural-language task into a strictly validated Plan DAG via LangGraph."""

    def __init__(
        self,
        *,
        llm_client: LLMClient,
        read_backend: ReadBackend,
        policy_service: PolicyService,
        max_validation_retries: int = DEFAULT_MAX_VALIDATION_RETRIES,
        max_read_calls: int = DEFAULT_MAX_READ_CALLS,
    ) -> None:
        self._max_validation_retries = max_validation_retries
        self._compiled_graph = build_planner_graph(
            llm_client=llm_client,
            read_backend=read_backend,
            policy_service=policy_service,
            max_read_calls=max_read_calls,
        )

    @property
    def compiled_graph(self) -> Any:
        return self._compiled_graph

    def plan_task(
        self,
        *,
        query: str,
        principal: Principal,
        policy: EffectivePolicy | None = None,
        conn: sqlite3.Connection | None = None,
        reference_now: datetime | None = None,
        timezone_name: str = DEFAULT_BUSINESS_TZ,
        explicit_branch_ids: list[str] | None = None,
        explicit_date_start: datetime | None = None,
        explicit_date_end_exclusive: datetime | None = None,
        allow_partial_completion: bool | None = None,
        versions: VersionStamp | None = None,
    ) -> PlannerResult:
        """Execute the compiled LangGraph planner and return a typed PlannerResult."""
        initial_state: PlannerGraphState = {
            "query": query,
            "principal": principal,
            "policy": policy,
            "conn": conn,
            "reference_now": reference_now,
            "timezone_name": timezone_name,
            "explicit_branch_ids": explicit_branch_ids,
            "explicit_date_start": explicit_date_start,
            "explicit_date_end_exclusive": explicit_date_end_exclusive,
            "allow_partial_completion": allow_partial_completion,
            "versions": versions,
            "max_validation_retries": self._max_validation_retries,
            "clarifications": [],
            "violations": [],
            "read_calls": [],
            "validation_attempts": 0,
        }
        final_state = self._compiled_graph.invoke(initial_state)
        status = final_state.get("status") or PlannerStatus.VALIDATION_FAILED
        return PlannerResult(
            status=status,
            context_bundle=final_state.get("context_bundle"),
            overview=final_state.get("overview"),
            remaining_order_ids=final_state.get("remaining_order_ids", []),
            intent=final_state.get("intent"),
            scope=final_state.get("scope"),
            plan=final_state.get("plan"),
            clarifications=final_state.get("clarifications", []),
            violations=final_state.get("violations", []),
            read_calls=final_state.get("read_calls", []),
            llm_meta=final_state.get("llm_meta"),
            validation_attempts=final_state.get("validation_attempts", 0),
            error_code=final_state.get("error_code"),
            error_message=final_state.get("error_message"),
        )
