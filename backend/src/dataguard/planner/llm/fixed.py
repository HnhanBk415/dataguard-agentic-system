"""Deterministic offline planner client (NFR-18) for demos without network or API key."""

from __future__ import annotations

import json
from collections import defaultdict
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from .base import LLMErrorCode, LLMProviderError, LLMRequest, LLMResponse

T = TypeVar("T", bound=BaseModel)

_DATA_TAG = "<UNTRUSTED_SCOPED_DATA>"


class FixedDemoLLMClient:
    """Proposes a plan from the scoped prompt data alone. No model, network or DB access.

    Activated only when `DATAGUARD_LLM_PROVIDER=fixed`. Like any other provider it has no
    authority: the proposal still goes through validation, policy, simulation and approval.
    """

    provider: str = "fixed"

    def __init__(self, *, model: str = "fixed-offline-v1") -> None:
        self.model = model

    def generate_structured(
        self, request: LLMRequest, output_model: type[T]
    ) -> tuple[T, LLMResponse]:
        try:
            payload = {"actions": _propose_actions(_scoped_data(request.user_prompt))}
            parsed = output_model.model_validate(payload)
        except (KeyError, TypeError, ValueError, ValidationError) as exc:
            raise LLMProviderError(
                LLMErrorCode.INVALID_STRUCTURED_OUTPUT,
                "Offline planner could not build a plan from the scoped context.",
                attempts=1,
            ) from exc
        return parsed, LLMResponse(
            provider=self.provider,
            model=self.model,
            raw_text=json.dumps(payload, ensure_ascii=False),
            attempts=1,
            latency_ms=0,
        )


def _scoped_data(prompt: str) -> dict[str, Any]:
    """Decode the data block as JSON, so tag-like text inside a note cannot end it early."""
    start = prompt.index(_DATA_TAG) + len(_DATA_TAG)
    data, _ = json.JSONDecoder().raw_decode(prompt[start:].lstrip())
    return data


def _propose_actions(data: dict[str, Any]) -> list[dict[str, Any]]:
    """Allocate along verified links within every balance, then set the matching status."""
    links = data["eligible_links"]
    allocated: dict[str, int] = defaultdict(int)  # per order
    spent: dict[str, int] = defaultdict(int)  # per payment
    for link in links:
        allocated[link["order_id"]] += link["existing_allocated_vnd"]
        spent[link["payment_id"]] += link["existing_allocated_vnd"]
    payable = {o["order_id"]: o for o in data["orders"]}
    balance = {p["payment_id"]: p["amount_vnd"] for p in data["payments"]}

    actions: list[dict[str, Any]] = []
    steps: dict[str, list[str]] = defaultdict(list)
    evidence: dict[str, list[str]] = defaultdict(list)
    for link in links:
        order_id, payment_id = link["order_id"], link["payment_id"]
        if order_id not in payable or payment_id not in balance:
            continue
        evidence[order_id] += link["evidence_ids"]
        amount = min(
            link["remaining_bound_vnd"],
            payable[order_id]["amount_vnd"] - allocated[order_id],
            balance[payment_id] - spent[payment_id],
        )
        if amount <= 0:
            continue
        allocated[order_id] += amount
        spent[payment_id] += amount
        action_id = f"alloc_{len(actions) + 1}"
        steps[order_id].append(action_id)
        actions.append(
            {
                "action_id": action_id,
                "tool": "allocate_payment",
                "args": {"payment_id": payment_id, "order_id": order_id, "amount_vnd": amount},
                "evidence_ids": link["evidence_ids"],
                "rationale": f"Phân bổ {payment_id} cho {order_id} theo chứng cứ đã xác minh.",
            }
        )
    for order_id, ids in evidence.items():
        order = payable[order_id]
        if allocated[order_id] <= 0:
            continue
        status = "Paid" if allocated[order_id] == order["amount_vnd"] else "Partial"
        if order["payment_status"] == status:
            continue
        actions.append(
            {
                "action_id": f"status_{len(actions) + 1}",
                "tool": "update_payment_status",
                "args": {"order_id": order_id, "status": status},
                "depends_on": steps[order_id],
                "evidence_ids": sorted(set(ids)),
                "rationale": f"Cập nhật {order_id} theo tổng tiền đã phân bổ.",
            }
        )
    return actions


__all__ = ["FixedDemoLLMClient"]
