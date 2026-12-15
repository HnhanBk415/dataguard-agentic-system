"""Opt-in live smoke test against real Google Gemini API (gemini-3.5-flash-lite).

Run manually with:
    DATAGUARD_RUN_LIVE_SMOKE=1 GEMINI_API_KEY=... python -m pytest tests/live/ -v
"""

from __future__ import annotations

import os

import pytest
from pydantic import Field, StrictInt

from dataguard.core.base import StrictModel
from dataguard.core.settings import load_settings
from dataguard.planner.llm import LLMRequest, create_llm_client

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
                "Extract branch_id and integer VND amount into the exact JSON schema."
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
