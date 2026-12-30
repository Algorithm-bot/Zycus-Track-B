"""Gemini API client wrapper with free-tier rate-limit retry and safe JSON parsing."""

from __future__ import annotations

import json
import random
import re
import time
from typing import Any, Callable

from google import genai
from google.genai import errors, types

from src.config import (
    DEFAULT_MODEL,
    INITIAL_BACKOFF_SEC,
    MAX_BACKOFF_SEC,
    MAX_RETRIES,
    get_api_key,
)


class GeminiError(RuntimeError):
    """Raised when Gemini API calls or response parsing fail."""


def _is_retryable(exc: Exception) -> bool:
    """Return True if an exception is a transient rate-limit or server error."""
    if isinstance(exc, errors.APIError):
        code = getattr(exc, "code", None)
        if code in (429, 500, 502, 503, 504):
            return True
    msg = str(exc).lower()
    return any(
        token in msg
        for token in (
            "429",
            "rate limit",
            "resource_exhausted",
            "quota",
            "too many requests",
            "503",
            "unavailable",
            "temporarily",
            "timeout",
        )
    )


def extract_json_payload(raw_text: str) -> Any:
    """Extract JSON object or array from model output, stripping markdown fences."""
    text = (raw_text or "").strip()
    if not text:
        raise GeminiError("Model returned an empty response.")

    # Strip ```json ... ``` or ``` ... ``` fences if present
    fence_match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text, re.IGNORECASE)
    if fence_match:
        text = fence_match.group(1).strip()

    try:
        return json.loads(text)
    except json.JSONDecodeError:
        # Try finding outermost { ... } or [ ... ]
        obj_start = text.find("{")
        arr_start = text.find("[")
        starts = [i for i in (obj_start, arr_start) if i != -1]
        if starts:
            start = min(starts)
            end_char = "}" if text[start] == "{" else "]"
            end = text.rfind(end_char)
            if end > start:
                try:
                    return json.loads(text[start : end + 1])
                except json.JSONDecodeError as exc:
                    raise GeminiError(f"Malformed JSON from model: {exc}") from exc
        raise GeminiError("Model output did not contain valid JSON.")


class GeminiService:
    """Thin wrapper around google.genai.Client with retry/backoff, pacing, and call counting."""

    def __init__(
        self,
        model_name: str = DEFAULT_MODEL,
        api_key: str | None = None,
        min_interval_sec: float = 4.2,
        on_retry: Callable[[str], None] | None = None,
    ):
        resolved_key = api_key or get_api_key()
        if not resolved_key:
            raise GeminiError(
                "GEMINI_API_KEY is not set. Set GEMINI_API_KEY in your environment or Streamlit secrets."
            )
        self.model_name = model_name
        self.client = genai.Client(api_key=resolved_key)
        self.api_calls = 0
        self.min_interval_sec = min_interval_sec
        self._last_call_ts = 0.0
        self.on_retry = on_retry

    def _pace(self) -> None:
        """Pace requests to stay under the free-tier 15 RPM limit."""
        if self.min_interval_sec <= 0:
            return
        elapsed = time.monotonic() - self._last_call_ts
        if self._last_call_ts > 0 and elapsed < self.min_interval_sec:
            time.sleep(self.min_interval_sec - elapsed)

    def generate_json(
        self,
        prompt: str,
        system_instruction: str,
        tools: list[Callable[..., Any]] | None = None,
        temperature: float = 0.1,
    ) -> Any:
        """Call Gemini with pacing + exponential backoff on rate limits and parse JSON output."""
        config_kwargs: dict[str, Any] = {
            "system_instruction": system_instruction,
            "temperature": temperature,
        }
        if tools:
            config_kwargs["tools"] = tools
        else:
            config_kwargs["response_mime_type"] = "application/json"

        config = types.GenerateContentConfig(**config_kwargs)

        last_exc: Exception | None = None
        for attempt in range(MAX_RETRIES + 1):
            try:
                self._pace()
                self._last_call_ts = time.monotonic()
                self.api_calls += 1
                response = self.client.models.generate_content(
                    model=self.model_name,
                    contents=prompt,
                    config=config,
                )
                return extract_json_payload(response.text or "")
            except Exception as exc:
                last_exc = exc
                if attempt < MAX_RETRIES and _is_retryable(exc):
                    if self.on_retry:
                        self.on_retry("Waiting for the model, retrying...")
                    delay = min(
                        65.0,
                        max(10.0, INITIAL_BACKOFF_SEC * (2 ** (attempt + 1)))
                        + random.uniform(0.2, 1.5),
                    )
                    time.sleep(delay)
                    continue
                break

        raise GeminiError(f"Gemini call failed after retries: {last_exc}") from last_exc
