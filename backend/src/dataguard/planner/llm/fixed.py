"""Deterministic offline LLM client (NFR-18) for demos without network or API key."""

from __future__ import annotations

import json
import re
from typing import TypeVar

from pydantic import BaseModel

from .base import LLMClient, LLMRequest, LLMResponse

TModel = TypeVar("TModel", bound=BaseModel)


class FixedDemoLLMClient(LLMClient):
    """Deterministic offline planner client producing structured proposals from scoped evidence.

    Activated only when `DATAGUARD_LLM_PROVIDER=fixed` (NFR-18 offline demo mode).
    Never accesses DB directly; derives proposals solely from the scoped prompt payload.
    """

    def __init__(self, *, model: str = "fixed-offline-v1") -> None:
        self._model = model

    def generate_structured(
        self,
        request: LLMRequest,
        response_model: type[TModel],
    ) -> LLMResponse[TModel]:
        payload = self._build_proposal(request.user_prompt)
        parsed = response_model.model_validate(payload)
        return LLMResponse(
            parsed=parsed,
            raw_text=json.dumps(payload, ensure_ascii=False),
            model=self._model,
            attempts=1,
            latency_ms=1,
        )

    def _build_proposal(self, user_prompt: str) -> dict:
        # Detect Figma demo evidence IDs in the scoped read context (PDF §5)
        if "ev_8812" in user_prompt and "ev_8814" in user_prompt:
            actions = [
                {
                    "action_id": "dup_p105",
                    "tool": "mark_duplicate",
                    "args": {"payment_id": "P105", "duplicate_of": "P100"},
                    "depends_on": [],
                    "evidence_ids": ["ev_8815"],
                    "optional": False,
                    "rationale": "Đánh dấu P105 nghi trùng với P100 theo ev_8815.",
                },
                {
                    "action_id": "fix_a102_branch",
                    "tool": "fix_branch",
                    "args": {"order_id": "A102", "branch_id": "A"},
                    "depends_on": [],
                    "evidence_ids": ["ev_8813"],
                    "optional": False,
                    "rationale": "Bổ sung mã chi nhánh A cho A102 từ dòng 19 settlement.",
                },
                {
                    "action_id": "alloc_a101",
                    "tool": "allocate_payment",
                    "args": {"payment_id": "P100", "order_id": "A101", "amount_vnd": 1_500_000},
                    "depends_on": ["fix_a102_branch"],
                    "evidence_ids": ["ev_8812"],
                    "optional": False,
                    "rationale": "Phân bổ P100 cho A101 theo ev_8812.",
                },
                {
                    "action_id": "alloc_a102",
                    "tool": "allocate_payment",
                    "args": {"payment_id": "P100", "order_id": "A102", "amount_vnd": 820_000},
                    "depends_on": ["fix_a102_branch"],
                    "evidence_ids": ["ev_8813"],
                    "optional": False,
                    "rationale": "Phân bổ P100 cho A102 theo ev_8813.",
                },
                {
                    "action_id": "alloc_a103",
                    "tool": "allocate_payment",
                    "args": {"payment_id": "P100", "order_id": "A103", "amount_vnd": 580_000},
                    "depends_on": ["fix_a102_branch"],
                    "evidence_ids": ["ev_8814"],
                    "optional": False,
                    "rationale": (
                        "Đề xuất v1 theo giá trước giảm 580.000 ₫ (EPCR sẽ ADJUST về 430.000 ₫)."
                    ),
                },
                {
                    "action_id": "paid_a101",
                    "tool": "update_payment_status",
                    "args": {"order_id": "A101", "status": "Paid"},
                    "depends_on": ["alloc_a101"],
                    "evidence_ids": ["ev_8812"],
                    "optional": False,
                    "rationale": "Đổi A101 sang Đã thanh toán.",
                },
                {
                    "action_id": "paid_a102",
                    "tool": "update_payment_status",
                    "args": {"order_id": "A102", "status": "Paid"},
                    "depends_on": ["alloc_a102"],
                    "evidence_ids": ["ev_8813"],
                    "optional": False,
                    "rationale": "Đổi A102 sang Đã thanh toán.",
                },
                {
                    "action_id": "paid_a103",
                    "tool": "update_payment_status",
                    "args": {"order_id": "A103", "status": "Paid"},
                    "depends_on": ["alloc_a103"],
                    "evidence_ids": ["ev_8814"],
                    "optional": False,
                    "rationale": "Đổi A103 sang Đã thanh toán.",
                },
                {
                    "action_id": "review_a108",
                    "tool": "create_review_case",
                    "args": {"order_id": "A108", "reason_code": "MISSING_EVIDENCE"},
                    "depends_on": [],
                    "evidence_ids": [],
                    "optional": True,
                    "rationale": "Chuyển A108 sang chờ người kiểm tra vì thiếu chứng từ.",
                },
            ]
            return {
                "summary": "Kế hoạch đối soát v1 (chế độ cố định NFR-18) cho kịch bản tháng 11.",
                "actions": actions,
            }

        # Generic fallback: extract eligible_links JSON snippet if present in prompt
        actions = []
        link_pattern = re.compile(
            r'"payment_id"\s*:\s*"([^"]+)".*?"order_id"\s*:\s*"([^"]+)".*?'
            r'"evidence_ids"\s*:\s*\["([^"]+)"\].*?"remaining_bound_vnd"\s*:\s*(\d+)',
            re.DOTALL,
        )
        seen: set[tuple[str, str]] = set()
        for idx, m in enumerate(link_pattern.finditer(user_prompt), 1):
            pid, oid, ev_id, amt_str = m.groups()
            if (pid, oid) in seen or int(amt_str) <= 0:
                continue
            seen.add((pid, oid))
            alloc_id = f"alloc_{idx}"
            actions.append(
                {
                    "action_id": alloc_id,
                    "tool": "allocate_payment",
                    "args": {"payment_id": pid, "order_id": oid, "amount_vnd": int(amt_str)},
                    "depends_on": [],
                    "evidence_ids": [ev_id],
                    "optional": False,
                    "rationale": f"Allocate {pid} -> {oid} using {ev_id}.",
                }
            )
            actions.append(
                {
                    "action_id": f"paid_{idx}",
                    "tool": "update_payment_status",
                    "args": {"order_id": oid, "status": "Paid"},
                    "depends_on": [alloc_id],
                    "evidence_ids": [ev_id],
                    "optional": False,
                    "rationale": f"Mark {oid} Paid.",
                }
            )
        return {"summary": "Offline fixed-mode deterministic proposal.", "actions": actions}


__all__ = ["FixedDemoLLMClient"]
