"""LLM adapter protocol, strict request/response schemas, and sanitized provider errors."""

from __future__ import annotations

from enum import StrEnum
from typing import Protocol, TypeVar

from pydantic import BaseModel, Field, StrictInt

from dataguard.core.base import StrictModel

T = TypeVar("T", bound=BaseModel)


class LLMErrorCode(StrEnum):
    MISSING_API_KEY = "MISSING_API_KEY"
    UNSUPPORTED_PROVIDER = "UNSUPPORTED_PROVIDER"
    PROVIDER_TIMEOUT = "PROVIDER_TIMEOUT"
    PROVIDER_API_ERROR = "PROVIDER_API_ERROR"
    INVALID_STRUCTURED_OUTPUT = "INVALID_STRUCTURED_OUTPUT"
    RETRY_EXHAUSTED = "RETRY_EXHAUSTED"


class LLMProviderError(RuntimeError):
    """Sanitized LLM provider failure (never exposes API keys or unscoped raw data)."""

    def __init__(
        self,
        code: LLMErrorCode,
        message: str,
        *,
        attempts: int = 0,
    ) -> None:
        self.code = code
        self.attempts = attempts
        super().__init__(message)


class LLMRequest(StrictModel):
    """Bounded structured generation request passed to an LLM adapter."""

    system_prompt: str = Field(min_length=1)
    user_prompt: str = Field(min_length=1)
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_output_tokens: StrictInt = Field(default=2048, ge=64, le=16384)
    timeout_seconds: StrictInt = Field(default=30, ge=1, le=120)
    max_retries: StrictInt = Field(default=2, ge=0, le=5)


class LLMResponse(StrictModel):
    """Metadata and raw structured output returned by an LLM adapter."""

    provider: str = Field(min_length=1)
    model: str = Field(min_length=1)
    raw_text: str
    attempts: StrictInt = Field(ge=1)
    latency_ms: StrictInt = Field(ge=0)
    input_tokens: StrictInt | None = Field(default=None, ge=0)
    output_tokens: StrictInt | None = Field(default=None, ge=0)
    is_test_double: bool = False


class LLMClient(Protocol):
    """Unified protocol for real LLM providers and test-only FakeLLM doubles."""

    @property
    def provider(self) -> str: ...

    @property
    def model(self) -> str: ...

    def generate_structured(
        self,
        request: LLMRequest,
        output_model: type[T],
    ) -> tuple[T, LLMResponse]: ...
