"""TEST-ONLY deterministic FakeLLM double for offline unit/integration tests.

NEVER import this module from production runtime code (src/dataguard/).
Live smoke tests must use real GeminiLLMClient with opt-in GEMINI_API_KEY.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from dataguard.planner.llm.base import (
    LLMErrorCode,
    LLMProviderError,
    LLMRequest,
    LLMResponse,
)

T = TypeVar("T", bound=BaseModel)


class FakeLLMClient:
    """Deterministic scripted LLM test double enforcing identical strict Pydantic validation."""

    TEST_ONLY: bool = True
    provider: str = "fake_test_only"

    def __init__(
        self,
        responses: Sequence[BaseModel | dict[str, Any] | str | Exception],
        *,
        model: str = "fake-deterministic-test-model",
    ) -> None:
        if not responses:
            raise ValueError("FakeLLMClient requires at least one scripted response")
        self._responses = list(responses)
        self._cursor = 0
        self.model = model
        self.calls: list[LLMRequest] = []

    def generate_structured(
        self,
        request: LLMRequest,
        output_model: type[T],
    ) -> tuple[T, LLMResponse]:
        max_attempts = max(1, request.max_retries + 1)
        last_error = "No scripted response matched schema."

        for attempt in range(1, max_attempts + 1):
            self.calls.append(request)
            idx = min(self._cursor, len(self._responses) - 1)
            item = self._responses[idx]
            self._cursor += 1

            if isinstance(item, LLMProviderError):
                raise item
            if isinstance(item, TimeoutError):
                if attempt == max_attempts:
                    raise LLMProviderError(
                        LLMErrorCode.PROVIDER_TIMEOUT,
                        "Simulated FakeLLM timeout.",
                        attempts=attempt,
                    ) from item
                continue
            if isinstance(item, Exception):
                raise LLMProviderError(
                    LLMErrorCode.PROVIDER_API_ERROR,
                    f"Simulated FakeLLM error: {item}",
                    attempts=attempt,
                ) from item

            if isinstance(item, BaseModel):
                raw_text = item.model_dump_json()
            elif isinstance(item, dict):
                raw_text = json.dumps(item, ensure_ascii=False)
            else:
                raw_text = str(item)

            try:
                json.loads(raw_text)
                parsed = output_model.model_validate_json(raw_text)
            except (json.JSONDecodeError, ValidationError) as exc:
                last_error = str(exc)[:250]
                if attempt == max_attempts:
                    raise LLMProviderError(
                        LLMErrorCode.RETRY_EXHAUSTED,
                        f"FakeLLM structured output failed after {attempt} attempts: {last_error}",
                        attempts=attempt,
                    ) from exc
                continue

            return parsed, LLMResponse(
                provider=self.provider,
                model=self.model,
                raw_text=raw_text,
                attempts=attempt,
                latency_ms=1,
                input_tokens=10,
                output_tokens=10,
                is_test_double=True,
            )

        raise LLMProviderError(
            LLMErrorCode.RETRY_EXHAUSTED,
            last_error,
            attempts=max_attempts,
        )
