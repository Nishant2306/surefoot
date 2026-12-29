"""Local models through Ollama. Free, private and slow: for development only."""

from __future__ import annotations

import httpx

from ..ports import ModelError, ModelRequest, ModelResponse
from .schema import provider_schema

DEFAULT_URL = "http://127.0.0.1:11434"
DEFAULT_MODEL = "gemma3:4b"


class OllamaModel:
    def __init__(
        self,
        client: httpx.AsyncClient,
        model: str = DEFAULT_MODEL,
        *,
        url: str = DEFAULT_URL,
        context_tokens: int = 8192,
        output_tokens: int = 2048,
    ) -> None:
        self._client = client
        self._model = model
        self._url = url
        self._context_tokens = context_tokens
        self._output_tokens = output_tokens

    @property
    def name(self) -> str:
        return f"ollama:{self._model}"

    async def generate(self, request: ModelRequest) -> ModelResponse:
        # Ollama silently cuts prompts that do not fit, which would look like a model that
        # ignored its sources. Three characters per token is a cautious estimate.
        needed = (len(request.system) + len(request.prompt)) // 3 + self._output_tokens
        if needed > self._context_tokens:
            raise ModelError(
                f"ollama: prompt needs about {needed} tokens of context, "
                f"limit is {self._context_tokens}",
                retryable=False,
            )
        try:
            response = await self._client.post(
                f"{self._url}/api/chat",
                json={
                    "model": self._model,
                    "messages": [
                        {"role": "system", "content": request.system},
                        {"role": "user", "content": request.prompt},
                    ],
                    "format": provider_schema(request.output_schema),
                    "stream": False,
                    "options": {
                        "num_ctx": self._context_tokens,
                        "num_predict": self._output_tokens,
                        "temperature": 0.2,
                    },
                },
            )
        except httpx.ConnectError as error:
            raise ModelError("ollama: not reachable, is it running?", retryable=False) from error
        except httpx.TransportError as error:
            raise ModelError(f"ollama: {type(error).__name__}", retryable=True) from error
        if response.status_code != 200:
            code = response.status_code
            hint = " (is the model installed?)" if code == 404 else ""
            raise ModelError(f"ollama: HTTP {code}{hint}", retryable=code == 429 or code >= 500)
        data = response.json()
        return ModelResponse(
            text=data["message"]["content"],
            input_tokens=data.get("prompt_eval_count", 0),
            output_tokens=data.get("eval_count", 0),
        )
