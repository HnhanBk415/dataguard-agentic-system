"""Opt-in live smoke test against real Google Gemini API (gemini-3.5-flash-lite).

Run manually with:
    DATAGUARD_RUN_LIVE_SMOKE=1 GEMINI_API_KEY=... python -m pytest tests/live/ -v
"""

from __future__ import annotations

import os
from datetime import datetime

import pytest
from pydantic import Field, StrictInt

from dataguard.core.base import StrictModel
from dataguard.core.policy_model import CumulativeBudget, TaskGoal, TaskScope
from dataguard.core.settings import load_settings
from dataguard.planner.llm import LLMRequest, create_llm_client
from dataguard.planner.prompts import (
    LLMPlanProposal,
    ScopedContextBundle,
    build_planner_prompts,
)

_LIVE_ENABLED = os.getenv("DATAGUARD_RUN_LIVE_SMOKE") == "1" and bool(
    os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")
)


class _LiveSmokeResponse(StrictModel):
    branch_id: str = Field(min_length=1)
    amount_vnd: StrictInt = Field(gt=0)


@pytest.mark.skipif(
    not _LIVE_ENABLED,
    reason="Opt-in live Gemini smoke test (set DATAGUARD_RUN_LIVE_SMOKE=1 and GEMINI_API_KEY).",
)
def test_live_gemini_35_flash_lite_structured_output() -> None:
    settings = load_settings()
    client = create_llm_client(settings)

    parsed, meta = client.generate_structured(
        LLMRequest(
            system_prompt=(
                "Extract branch_id and integer VND amount into the exact JSON schema. "
                "branch_id is only the code: 'B' for 'Chi nhánh B'."
            ),
            user_prompt="Chi nhánh A có đơn hàng A101 trị giá 250000 VND.",
            temperature=0.0,
            max_retries=1,
        ),
        _LiveSmokeResponse,
    )
    assert parsed.branch_id == "A"
    assert parsed.amount_vnd == 250_000
    assert meta.provider == "gemini"
    assert meta.is_test_double is False


@pytest.mark.skipif(not _LIVE_ENABLED, reason="Opt-in live Gemini smoke test.")
def test_live_gemini_proposes_one_allocation_and_one_status_per_order() -> None:
    """The real plan contract, with synthetic data."""
    scope = TaskScope(
        task_id="TASK-LIVE",
        tenant_id="coffee-001",
        branch_ids=["A"],
        date_start=datetime.fromisoformat("2026-12-09T00:00:00+07:00"),
        date_end_exclusive=datetime.fromisoformat("2026-12-10T00:00:00+07:00"),
        purpose="reconciliation",
        goals=[TaskGoal(goal_id="GOAL-1", description="Reconcile orders")],
    )
    context = ScopedContextBundle(
        orders=[{"order_id": "O1", "amount_vnd": 250000, "payment_status": "Pending"}],
        payments=[{"payment_id": "P1", "amount_vnd": 250000, "effective_status": "Confirmed"}],
        eligible_links=[
            {
                "payment_id": "P1",
                "order_id": "O1",
                "evidence_ids": ["EV-1"],
                "max_amount_vnd": 250000,
                "existing_allocated_vnd": 0,
                "remaining_bound_vnd": 250000,
            }
        ],
        available_evidence_ids=["EV-1"],
    )
    system, user = build_planner_prompts(scope, context, budgets=CumulativeBudget())
    proposal, _ = create_llm_client(load_settings()).generate_structured(
        LLMRequest(system_prompt=system, user_prompt=user, timeout_seconds=60), LLMPlanProposal
    )
    assert [(a.tool, a.evidence_ids) for a in proposal.actions] == [
        ("allocate_payment", ["EV-1"]),
        ("update_payment_status", ["EV-1"]),
    ]
    assert proposal.actions[0].args == {
        "payment_id": "P1",
        "order_id": "O1",
        "amount_vnd": 250000,
    }
