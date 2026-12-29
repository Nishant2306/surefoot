"""Model adapters against a fake network: request shape, usage and error handling."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest

from surefoot.adapters.gemini import GeminiModel
from surefoot.adapters.ollama import OllamaModel
from surefoot.adapters.schema import provider_schema
from surefoot.ports import ModelError, ModelRequest
from surefoot.state import StageId
from surefoot.workflow.schemas import Brief, Plan, Review, SpecialistReport, Verdict

KEY = "secret-key"
REQUEST = ModelRequest(
    stage=StageId.REVIEW, system="Be strict.", prompt="Private source text.", output_schema=Verdict
)
ANSWER = '{"approved": true, "issues": []}'

Handler = Callable[[httpx.Request], httpx.Response]


def client(handler: Handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def replies(status: int, body: Any) -> Handler:
    return lambda request: httpx.Response(status, json=body)


def raises(error: Exception) -> Handler:
    def handler(request: httpx.Request) -> httpx.Response:
        raise error

    return handler


def gemini(handler: Handler) -> GeminiModel:
    return GeminiModel(client(handler), KEY)


def ollama(handler: Handler, **options: Any) -> OllamaModel:
    return OllamaModel(client(handler), "gemma3:1b", **options)


def google_error(code: int, status: str, *details: dict[str, Any]) -> dict[str, Any]:
    message = "Bad request near: Private source text."
    return {"error": {"code": code, "message": message, "status": status, "details": details}}


# --- schema ---


@pytest.mark.parametrize("model", [Plan, SpecialistReport, Brief, Verdict, Review])
def test_schemas_are_self_contained_and_strict(model: type[Any]) -> None:
    def check(node: Any) -> None:
        if isinstance(node, dict):
            assert "$ref" not in node
            if node.get("type") == "object":
                assert node["additionalProperties"] is False
                assert set(node["required"]) == set(node["properties"])
            for value in node.values():
                check(value)
        elif isinstance(node, list):
            for item in node:
                check(item)

    schema = provider_schema(model)
    assert "$defs" not in schema
    check(schema)


def test_schema_keeps_a_field_that_is_named_like_a_keyword() -> None:
    from pydantic import BaseModel

    class Page(BaseModel):
        title: str
        default: int = 0

    schema = provider_schema(Page)
    assert schema["required"] == ["title", "default"]
    assert schema["properties"] == {"title": {"type": "string"}, "default": {"type": "integer"}}


# --- gemini ---


async def test_gemini_sends_the_documented_request() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": "{}"}]}}]})

    await gemini(handler).generate(REQUEST)
    [request] = seen
    body = json.loads(request.content)
    assert request.url.path.endswith("/models/gemini-3.5-flash-lite:generateContent")
    assert request.headers["x-goog-api-key"] == KEY
    assert KEY not in str(request.url)
    assert body["systemInstruction"]["parts"][0]["text"] == "Be strict."
    assert body["generationConfig"]["responseJsonSchema"] == provider_schema(Verdict)


async def test_gemini_hides_thoughts_but_counts_their_tokens() -> None:
    body = {
        "candidates": [
            {"content": {"parts": [{"text": "Hmm.", "thought": True}, {"text": ANSWER}]}}
        ],
        "usageMetadata": {
            "promptTokenCount": 100,
            "candidatesTokenCount": 20,
            "thoughtsTokenCount": 5,
        },
    }
    response = await gemini(replies(200, body)).generate(REQUEST)
    assert response.text == ANSWER
    assert (response.input_tokens, response.output_tokens) == (100, 25)


RETRY_INFO = {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "17.5s"}
BAD_KEY = {"@type": "type.googleapis.com/google.rpc.ErrorInfo", "reason": "API_KEY_INVALID"}


def quota(quota_id: str) -> dict[str, Any]:
    return {
        "@type": "type.googleapis.com/google.rpc.QuotaFailure",
        "violations": [{"quotaId": quota_id}],
    }


@pytest.mark.parametrize(
    ("code", "status", "details", "retryable", "retry_after"),
    [
        (429, "RESOURCE_EXHAUSTED", [quota("RequestsPerMinute"), RETRY_INFO], True, 17.5),
        (429, "RESOURCE_EXHAUSTED", [quota("RequestsPerDay"), RETRY_INFO], False, 17.5),
        (429, "RESOURCE_EXHAUSTED", [], True, 0),
        (503, "UNAVAILABLE", [], True, 0),
        (500, "INTERNAL", [{**RETRY_INFO, "retryDelay": "soon"}], True, 0),
        (400, "INVALID_ARGUMENT", [BAD_KEY], False, 0),
        (403, "PERMISSION_DENIED", [], False, 0),
        (404, "NOT_FOUND", [], False, 0),
    ],
)
async def test_gemini_errors_are_classified(
    code: int, status: str, details: list[dict[str, Any]], retryable: bool, retry_after: float
) -> None:
    with pytest.raises(ModelError) as caught:
        await gemini(replies(code, google_error(code, status, *details))).generate(REQUEST)
    assert (caught.value.retryable, caught.value.retry_after) == (retryable, retry_after)
    assert status in str(caught.value)


async def test_gemini_errors_never_repeat_the_prompt_or_the_key() -> None:
    body = google_error(400, "INVALID_ARGUMENT", BAD_KEY)
    with pytest.raises(ModelError) as caught:
        await gemini(replies(400, body)).generate(REQUEST)
    assert str(caught.value) == "gemini: HTTP 400 INVALID_ARGUMENT API_KEY_INVALID"


@pytest.mark.parametrize("body", ["not json", b"[]", b'{"error": "text"}'])
async def test_gemini_survives_an_unreadable_error(body: str | bytes) -> None:
    with pytest.raises(ModelError, match="HTTP 502") as caught:
        await gemini(lambda request: httpx.Response(502, content=body)).generate(REQUEST)
    assert caught.value.retryable


@pytest.mark.parametrize(
    ("body", "retryable"),
    [
        ({"promptFeedback": {"blockReason": "PROHIBITED_CONTENT"}}, False),
        ({"candidates": [{"finishReason": "SAFETY"}]}, False),
        ({"candidates": [{"finishReason": "OTHER"}]}, True),
        ({}, True),
    ],
)
async def test_gemini_empty_answers(body: dict[str, Any], retryable: bool) -> None:
    with pytest.raises(ModelError, match="empty answer") as caught:
        await gemini(replies(200, body)).generate(REQUEST)
    assert caught.value.retryable is retryable


async def test_gemini_network_failure_is_retryable() -> None:
    with pytest.raises(ModelError, match="ConnectError") as caught:
        await gemini(raises(httpx.ConnectError("refused"))).generate(REQUEST)
    assert caught.value.retryable


# --- ollama ---


async def test_ollama_sends_the_schema_and_reads_usage() -> None:
    seen: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(json.loads(request.content))
        return httpx.Response(
            200, json={"message": {"content": ANSWER}, "prompt_eval_count": 9, "eval_count": 4}
        )

    response = await ollama(handler).generate(REQUEST)
    assert (response.text, response.input_tokens, response.output_tokens) == (ANSWER, 9, 4)
    [body] = seen
    assert body["format"] == provider_schema(Verdict)
    assert body["stream"] is False
    assert body["options"]["num_ctx"] == 8192


async def test_ollama_refuses_a_prompt_it_would_silently_cut() -> None:
    model = ollama(raises(AssertionError("must not be called")), context_tokens=2050)
    with pytest.raises(ModelError, match="tokens of context") as caught:
        await model.generate(REQUEST)
    assert not caught.value.retryable


@pytest.mark.parametrize(
    ("handler", "message", "retryable"),
    [
        (raises(httpx.ConnectError("refused")), "is it running", False),
        (raises(httpx.ReadError("dropped")), "ReadError", True),
        (replies(404, {"error": "no model"}), "is the model installed", False),
        (replies(500, {"error": "out of memory"}), "HTTP 500", True),
    ],
)
async def test_ollama_errors_are_classified(
    handler: Handler, message: str, retryable: bool
) -> None:
    with pytest.raises(ModelError, match=message) as caught:
        await ollama(handler).generate(REQUEST)
    assert caught.value.retryable is retryable
