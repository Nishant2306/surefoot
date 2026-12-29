"""Google Gemini through its REST API."""

from __future__ import annotations

from typing import Any

import httpx

from ..ports import ModelError, ModelRequest, ModelResponse
from .schema import provider_schema

ENDPOINT = "https://generativelanguage.googleapis.com/v1beta/models"
DEFAULT_MODEL = "gemini-3.5-flash-lite"
MAX_OUTPUT_TOKENS = 8192


class GeminiModel:
    def __init__(self, client: httpx.AsyncClient, api_key: str, model: str = DEFAULT_MODEL) -> None:
        self._client = client
        self._api_key = api_key
        self._model = model

    @property
    def name(self) -> str:
        return f"gemini:{self._model}"

    async def generate(self, request: ModelRequest) -> ModelResponse:
        body = {
            "systemInstruction": {"parts": [{"text": request.system}]},
            "contents": [{"role": "user", "parts": [{"text": request.prompt}]}],
            "generationConfig": {
                "responseMimeType": "application/json",
                "responseJsonSchema": provider_schema(request.output_schema),
                "maxOutputTokens": MAX_OUTPUT_TOKENS,
            },
        }
        try:
            response = await self._client.post(
                f"{ENDPOINT}/{self._model}:generateContent",
                headers={"x-goog-api-key": self._api_key},
                json=body,
            )
        except httpx.TransportError as error:
            raise ModelError(f"gemini: {type(error).__name__}", retryable=True) from error
        if response.status_code != 200:
            raise _failure(response)
        return _answer(response.json())


def _answer(data: dict[str, Any]) -> ModelResponse:
    candidate = (data.get("candidates") or [{}])[0]
    parts = candidate.get("content", {}).get("parts", [])
    text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
    if not text:
        reason = (
            data.get("promptFeedback", {}).get("blockReason")
            or candidate.get("finishReason")
            or "no candidates"
        )
        # A blocked prompt stays blocked. An empty answer for any other reason may not repeat.
        blocked = reason in ("SAFETY", "PROHIBITED_CONTENT", "BLOCKLIST", "SPII")
        raise ModelError(f"gemini: empty answer ({reason})", retryable=not blocked)
    usage = data.get("usageMetadata", {})
    return ModelResponse(
        text=text,
        input_tokens=usage.get("promptTokenCount", 0),
        # Thinking is billed as output but counted separately.
        output_tokens=usage.get("candidatesTokenCount", 0) + usage.get("thoughtsTokenCount", 0),
    )


def _failure(response: httpx.Response) -> ModelError:
    """Classify an error using its codes only. Provider messages can echo the prompt."""
    try:
        error = response.json()["error"]
        status, details = str(error.get("status", "")), error.get("details", [])
    except (ValueError, KeyError, TypeError, AttributeError):
        status, details = "", []

    retry_after, daily_quota, reasons = 0.0, False, []
    for detail in details:
        kind = str(detail.get("@type", ""))
        if kind.endswith("RetryInfo"):
            retry_after = _seconds(detail.get("retryDelay"))
        elif kind.endswith("QuotaFailure"):
            violations = detail.get("violations", [])
            daily_quota = any("PerDay" in str(v.get("quotaId", "")) for v in violations)
        elif kind.endswith("ErrorInfo"):
            reasons.append(str(detail.get("reason", "")))

    code = response.status_code
    # Waiting seconds cannot help once a daily quota is gone.
    retryable = code in (408, 429) or code >= 500
    label = " ".join(
        ["gemini: HTTP", str(code), status, *reasons, *(["daily quota"] if daily_quota else [])]
    )
    return ModelError(
        label.strip(), retryable=retryable and not daily_quota, retry_after=retry_after
    )


def _seconds(duration: object) -> float:
    try:
        return max(0.0, float(str(duration).removesuffix("s")))
    except ValueError:
        return 0.0
