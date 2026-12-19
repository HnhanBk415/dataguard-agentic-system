"""Unit tests for GeminiLLMClient (google-genai) and test-only FakeLLMClient."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from google import genai
from google.genai import types
from pydantic import Field, StrictInt
from tests.fixtures.fake_llm import FakeLLMClient

from dataguard.core.base import StrictModel
from dataguard.core.settings import load_settings
from dataguard.planner.llm import (
    DEFAULT_GEMINI_MODEL,
    GeminiLLMClient,
    LLMErrorCode,
    LLMProviderError,
    LLMRequest,
    create_llm_client,
)
from dataguard.planner.prompts import LLMPlanProposal


class _SamplePlanProposal(StrictModel):
    summary: str = Field(min_length=1)
    allocated_vnd: StrictInt = Field(gt=0)


class _StubGeminiSDK:
    """In-memory stub mimicking google.genai.Client.models.generate_content."""

    def __init__(self, responses: list[Any]) -> None:
        self._responses = list(responses)
        self.calls: list[dict[str, Any]] = []
        self.models = self

    def generate_content(self, *, model: str, contents: str, config: Any) -> Any:
        self.calls.append({"model": model, "contents": contents, "config": config})
        nxt = self._responses.pop(0)
        if isinstance(nxt, Exception):
            raise nxt
        return nxt


def _sdk_reply(text: str, prompt_tokens: int = 42, cand_tokens: int = 18) -> Any:
    return SimpleNamespace(
        text=text,
        usage_metadata=SimpleNamespace(
            prompt_token_count=prompt_tokens,
            candidates_token_count=cand_tokens,
        ),
    )


def _sample_request(max_retries: int = 2) -> LLMRequest:
    return LLMRequest(
        system_prompt="Return strict JSON matching the schema.",
        user_prompt="Propose reconciliation for order A101.",
        max_retries=max_retries,
    )


def test_default_settings_use_gemini_35_flash_lite() -> None:
    settings = load_settings()
    assert settings.llm_provider == "gemini"
    assert settings.llm_model == "gemini-3.5-flash-lite"
    assert DEFAULT_GEMINI_MODEL == "gemini-3.5-flash-lite"


def test_create_llm_client_requires_api_key_and_rejects_unknown_provider(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
) -> None:
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GOOGLE_API_KEY", raising=False)

    settings = load_settings().model_copy(update={"repo_root": tmp_path})
    with pytest.raises(LLMProviderError) as exc_info:
        create_llm_client(settings)
    assert exc_info.value.code == LLMErrorCode.MISSING_API_KEY

    (tmp_path / ".env").write_text("GEMINI_API_KEY=test-local-only\n", encoding="utf-8")
    assert create_llm_client(settings).provider == "gemini"
    client = create_llm_client(settings, api_key="test-key-only")
    assert isinstance(client, GeminiLLMClient)
    assert client.provider == "gemini"
    assert client.model == "gemini-3.5-flash-lite"

    bad_settings = load_settings(llm_provider="unknown_fake_provider")
    with pytest.raises(LLMProviderError) as bad_exc:
        create_llm_client(bad_settings)
    assert bad_exc.value.code == LLMErrorCode.UNSUPPORTED_PROVIDER


def test_gemini_client_parses_structured_output_and_fenced_json() -> None:
    fenced = '```json\n{"summary": "Allocate P100 to A101", "allocated_vnd": 250000}\n```'
    sdk = _StubGeminiSDK([_sdk_reply(fenced)])
    client = GeminiLLMClient(model="gemini-3.5-flash-lite", sdk_client=sdk)

    parsed, meta = client.generate_structured(_sample_request(), _SamplePlanProposal)

    assert parsed.summary == "Allocate P100 to A101"
    assert parsed.allocated_vnd == 250_000
    assert meta.provider == "gemini"
    assert meta.model == "gemini-3.5-flash-lite"
    assert meta.attempts == 1
    assert meta.input_tokens == 42
    assert meta.output_tokens == 18
    assert meta.is_test_double is False
    assert sdk.calls[0]["model"] == "gemini-3.5-flash-lite"


def test_gemini_client_bounded_retry_recovers_after_schema_violation() -> None:
    bad_extra_field = json.dumps(
        {"summary": "Bad", "allocated_vnd": 250_000, "secret_override": True}
    )
    good_payload = json.dumps({"summary": "Valid retry", "allocated_vnd": 250_000})
    sdk = _StubGeminiSDK([_sdk_reply(bad_extra_field), _sdk_reply(good_payload)])
    client = GeminiLLMClient(sdk_client=sdk)

    parsed, meta = client.generate_structured(_sample_request(max_retries=2), _SamplePlanProposal)

    assert parsed.summary == "Valid retry"
    assert meta.attempts == 2
    assert len(sdk.calls) == 2
    assert "[SCHEMA_CORRECTION_REQUIRED]" in sdk.calls[1]["contents"]


def test_gemini_client_fails_closed_when_retries_exhausted_or_timeout() -> None:
    sdk_bad = _StubGeminiSDK([_sdk_reply("not json"), _sdk_reply('{"allocated_vnd": -5}')])
    client_bad = GeminiLLMClient(sdk_client=sdk_bad)

    with pytest.raises(LLMProviderError) as exc_info:
        client_bad.generate_structured(_sample_request(max_retries=1), _SamplePlanProposal)
    assert exc_info.value.code == LLMErrorCode.RETRY_EXHAUSTED
    assert exc_info.value.attempts == 2

    sdk_timeout = _StubGeminiSDK([TimeoutError("deadline exceeded"), TimeoutError("again")])
    client_timeout = GeminiLLMClient(sdk_client=sdk_timeout)
    with pytest.raises(LLMProviderError) as timeout_exc:
        client_timeout.generate_structured(_sample_request(max_retries=1), _SamplePlanProposal)
    assert timeout_exc.value.code == LLMErrorCode.PROVIDER_TIMEOUT
    assert timeout_exc.value.attempts == 2


def test_gemini_client_redacts_api_key_from_provider_error_messages() -> None:
    fake_secret = "AIzaSyFAKEKEY1234567890ABCDEFGHIJK"
    sdk = _StubGeminiSDK([RuntimeError(f"403 invalid key {fake_secret}")])
    client = GeminiLLMClient(api_key=fake_secret, sdk_client=sdk)

    with pytest.raises(LLMProviderError) as exc_info:
        client.generate_structured(_sample_request(max_retries=0), _SamplePlanProposal)
    assert exc_info.value.code == LLMErrorCode.PROVIDER_API_ERROR
    assert fake_secret not in str(exc_info.value)
    assert "[REDACTED" in str(exc_info.value)


def test_fake_llm_client_is_explicitly_test_only_and_validates_strictly() -> None:
    fake = FakeLLMClient(
        [
            {"summary": "bad", "allocated_vnd": "not_an_int"},
            _SamplePlanProposal(summary="Deterministic test", allocated_vnd=200_000),
        ]
    )
    assert fake.TEST_ONLY is True

    parsed, meta = fake.generate_structured(_sample_request(max_retries=2), _SamplePlanProposal)
    assert parsed.allocated_vnd == 200_000
    assert meta.is_test_double is True
    assert meta.provider == "fake_test_only"
    assert meta.attempts == 2


def test_real_sdk_sends_a_plan_schema_the_developer_api_accepts() -> None:
    """Only the network is replaced: the SDK itself refuses or rewrites unsupported schemas."""
    sent: list[dict[str, Any]] = []

    def reply(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        part = {"text": '{"actions": []}'}
        return httpx.Response(
            200, json={"candidates": [{"content": {"role": "model", "parts": [part]}}]}
        )

    sdk = genai.Client(
        api_key="test-key-only",
        http_options=types.HttpOptions(client_args={"transport": httpx.MockTransport(reply)}),
    )
    client = GeminiLLMClient(api_key="test-key-only", sdk_client=sdk)
    proposal, _ = client.generate_structured(_sample_request(), LLMPlanProposal)
    assert proposal.actions == []
    config = sent[0]["generationConfig"]
    assert "responseSchema" not in config
    assert config["responseJsonSchema"] == LLMPlanProposal.model_json_schema()
