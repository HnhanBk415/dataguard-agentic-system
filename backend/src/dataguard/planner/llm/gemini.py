"""Google Gemini LLM adapter using the official google-genai SDK (gemini-3.5-flash-lite)."""

from __future__ import annotations

import json
import os
import re
import time
from typing import Any, TypeVar

from pydantic import BaseModel, ValidationError

from dataguard.core.settings import AppSettings
from dataguard.planner.llm.base import (
    LLMClient,
    LLMErrorCode,
    LLMProviderError,
    LLMRequest,
    LLMResponse,
)

T = TypeVar("T", bound=BaseModel)

DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"


def _strip_json_code_fence(text: str) -> str:
    stripped = text.strip()
    fence_match = re.fullmatch(r"```(?:json)?\s*(.*?)\s*```", stripped, flags=re.DOTALL)
    return fence_match.group(1).strip() if fence_match else stripped


def _sanitize_error_message(message: str, secret: str | None) -> str:
    cleaned = message
    if secret:
        cleaned = cleaned.replace(secret, "[REDACTED]")
    cleaned = re.sub(r"AIza[0-9A-Za-z\-_]{20,}", "[REDACTED_KEY]", cleaned)
    return cleaned[:300]


def _extract_token_counts(sdk_response: Any) -> tuple[int | None, int | None]:
    usage = getattr(sdk_response, "usage_metadata", None)
    if usage is None:
        return None, None
    in_tok = getattr(usage, "prompt_token_count", None)
    out_tok = getattr(usage, "candidates_token_count", None)
    return (
        int(in_tok) if isinstance(in_tok, int) and not isinstance(in_tok, bool) else None,
        int(out_tok) if isinstance(out_tok, int) and not isinstance(out_tok, bool) else None,
    )


class GeminiLLMClient:
    """Real Google Gemini structured-output adapter with bounded timeout and retries."""

    provider: str = "gemini"

    def __init__(
        self,
        *,
        model: str = DEFAULT_GEMINI_MODEL,
        api_key: str | None = None,
        timeout_seconds: int = 30,
        max_retries: int = 2,
        sdk_client: Any | None = None,
    ) -> None:
        self.model = model.strip() or DEFAULT_GEMINI_MODEL
        self.timeout_seconds = timeout_seconds
        self.default_max_retries = max_retries
        self._sdk_client = sdk_client
        self._api_key = api_key or os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")

        if self._sdk_client is None and not self._api_key:
            raise LLMProviderError(
                LLMErrorCode.MISSING_API_KEY,
                "GEMINI_API_KEY (or GOOGLE_API_KEY) is required for live Gemini execution.",
            )

    def _get_sdk_client(self, timeout_seconds: int) -> Any:
        if self._sdk_client is not None:
            return self._sdk_client

        try:
            from google import genai
            from google.genai import types
        except ImportError as exc:
            raise LLMProviderError(
                LLMErrorCode.PROVIDER_API_ERROR,
                "google-genai SDK is not installed; install dependencies via pip install -e .",
            ) from exc

        return genai.Client(
            api_key=self._api_key,
            http_options=types.HttpOptions(timeout=int(timeout_seconds) * 1000),
        )

    def _build_config(self, request: LLMRequest, output_model: type[BaseModel]) -> Any:
        try:
            from google.genai import types

            return types.GenerateContentConfig(
                system_instruction=request.system_prompt,
                temperature=request.temperature,
                max_output_tokens=request.max_output_tokens,
                response_mime_type="application/json",
                # Not response_schema: the Gemini Developer API rejects additionalProperties there,
                # which every StrictModel and free-form dict produces.
                response_json_schema=output_model.model_json_schema(),
            )
        except ImportError:
            # Fallback config dict only if google-genai types absent during injected-client tests
            return {
                "system_instruction": request.system_prompt,
                "temperature": request.temperature,
                "max_output_tokens": request.max_output_tokens,
                "response_mime_type": "application/json",
                "response_json_schema": output_model.model_json_schema(),
            }

    def generate_structured(
        self,
        request: LLMRequest,
        output_model: type[T],
    ) -> tuple[T, LLMResponse]:
        """Call Gemini with strict JSON schema output and bounded validation retries."""
        timeout_sec = request.timeout_seconds or self.timeout_seconds
        retries = (
            request.max_retries if request.max_retries is not None else self.default_max_retries
        )
        max_attempts = max(1, retries + 1)
        client = self._get_sdk_client(timeout_sec)
        config = self._build_config(request, output_model)

        started = time.monotonic()
        prompt = request.user_prompt
        last_error_code = LLMErrorCode.INVALID_STRUCTURED_OUTPUT
        last_error_msg = "Model returned empty structured output."

        for attempt in range(1, max_attempts + 1):
            try:
                sdk_response = client.models.generate_content(
                    model=self.model,
                    contents=prompt,
                    config=config,
                )
            except TimeoutError as exc:
                last_error_code = LLMErrorCode.PROVIDER_TIMEOUT
                last_error_msg = f"Gemini request timed out after {timeout_sec}s."
                if attempt == max_attempts:
                    raise LLMProviderError(
                        LLMErrorCode.PROVIDER_TIMEOUT,
                        last_error_msg,
                        attempts=attempt,
                    ) from exc
                continue
            except Exception as exc:
                err_name = type(exc).__name__.lower()
                safe_msg = _sanitize_error_message(str(exc), self._api_key)
                if "timeout" in err_name or "timed out" in safe_msg.lower():
                    last_error_code = LLMErrorCode.PROVIDER_TIMEOUT
                    last_error_msg = f"Gemini request timed out: {safe_msg}"
                    if attempt == max_attempts:
                        raise LLMProviderError(
                            LLMErrorCode.PROVIDER_TIMEOUT,
                            last_error_msg,
                            attempts=attempt,
                        ) from exc
                    continue
                raise LLMProviderError(
                    LLMErrorCode.PROVIDER_API_ERROR,
                    f"Gemini provider error ({type(exc).__name__}): {safe_msg}",
                    attempts=attempt,
                ) from exc

            raw_text = getattr(sdk_response, "text", None) or ""
            cleaned = _strip_json_code_fence(raw_text)
            try:
                # Ensure valid JSON before Pydantic validation for clearer diagnostics
                json.loads(cleaned)
                parsed = output_model.model_validate_json(cleaned)
            except (json.JSONDecodeError, ValidationError) as exc:
                last_error_code = LLMErrorCode.INVALID_STRUCTURED_OUTPUT
                if isinstance(exc, ValidationError):
                    short_errors = [
                        f"{'.'.join(str(p) for p in e.get('loc', ()))}: {e.get('msg', 'invalid')}"
                        for e in exc.errors()[:5]
                    ]
                    last_error_msg = "; ".join(short_errors)
                else:
                    last_error_msg = f"Malformed JSON output: {exc.msg}"

                if attempt == max_attempts:
                    raise LLMProviderError(
                        LLMErrorCode.RETRY_EXHAUSTED,
                        f"Structured output validation failed after {attempt} attempts: "
                        f"{last_error_msg}",
                        attempts=attempt,
                    ) from exc

                prompt = (
                    f"{request.user_prompt}\n\n"
                    "[SCHEMA_CORRECTION_REQUIRED]\n"
                    f"Previous output violated strict JSON schema: {last_error_msg}. "
                    "Return ONLY a single valid JSON object matching the exact schema with no "
                    "extra keys."
                )
                continue

            elapsed_ms = int((time.monotonic() - started) * 1000)
            in_tok, out_tok = _extract_token_counts(sdk_response)
            return parsed, LLMResponse(
                provider=self.provider,
                model=self.model,
                raw_text=cleaned,
                attempts=attempt,
                latency_ms=elapsed_ms,
                input_tokens=in_tok,
                output_tokens=out_tok,
                is_test_double=False,
            )

        raise LLMProviderError(last_error_code, last_error_msg, attempts=max_attempts)


def create_llm_client(settings: AppSettings, *, api_key: str | None = None) -> LLMClient:
    """Instantiate the configured real LLM provider (never silently falls back to FakeLLM)."""
    from dotenv import dotenv_values

    provider = settings.llm_provider.strip().lower()
    if provider == "fixed":
        from .fixed import FixedDemoLLMClient

        return FixedDemoLLMClient(model=settings.llm_model)
    if provider == "gemini":
        return GeminiLLMClient(
            model=settings.llm_model,
            api_key=(
                api_key
                or os.getenv("GEMINI_API_KEY")
                or os.getenv("GOOGLE_API_KEY")
                or dotenv_values(settings.repo_root / ".env", interpolate=False).get(
                    "GEMINI_API_KEY"
                )
            ),
            timeout_seconds=settings.llm_timeout_seconds,
        )
    raise LLMProviderError(
        LLMErrorCode.UNSUPPORTED_PROVIDER,
        f"Unsupported LLM provider '{settings.llm_provider}'. "
        "Configured provider must be 'gemini'.",
    )
