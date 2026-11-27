"""OpenAI-compatible remote LLM client (e.g. Nebius Token Factory, OpenRouter, vLLM).

Satisfies :class:`~ai_analysis.llm.base.LLMClient` (ADR-006) with deterministic
greedy sampling (``temperature=0``, ``top_p=1``, ``seed=42``).
"""

from __future__ import annotations

import json
import logging
import os
import time
from typing import Any, AsyncIterator, Dict, List, Optional
from urllib.parse import urlparse

import httpx

from ai_analysis.llm.base import LLMClient, LLMResponse, ToolCall

logger = logging.getLogger(__name__)

DEFAULT_OPENAI_BASE_URL = "https://api.tokenfactory.nebius.com/v1"
DEFAULT_OPENAI_MODEL = "Qwen/Qwen3-30B-A3B-Instruct-2507"
DEFAULT_SEED = 42
DEFAULT_TIMEOUT = 120.0


class OpenAICompatibleError(RuntimeError):
    """Raised when the remote OpenAI-compatible endpoint fails."""


class OpenAICompatibleClient(LLMClient):
    """Client for OpenAI-compatible ``/chat/completions`` endpoints."""

    name = "openai_compatible"
    enabled = True

    def __init__(
        self,
        model: Optional[str] = None,
        base_url: Optional[str] = None,
        api_key: Optional[str] = None,
        *,
        seed: int = DEFAULT_SEED,
        timeout: float = DEFAULT_TIMEOUT,
        max_tokens: int = 400,
        client: Optional[httpx.Client] = None,
    ):
        self.model = model or os.getenv("REPOATLAS_LLM_MODEL") or DEFAULT_OPENAI_MODEL
        raw_url = (base_url or os.getenv("REPOATLAS_LLM_BASE_URL") or DEFAULT_OPENAI_BASE_URL).strip().rstrip("/")
        parsed = urlparse(raw_url)
        host = (parsed.hostname or "").lower()
        if parsed.scheme != "https" and not (parsed.scheme == "http" and host in {"127.0.0.1", "localhost", "::1"}):
            raise OpenAICompatibleError("REPOATLAS_LLM_BASE_URL must use https:// for remote LLM endpoints.")
        if parsed.username or parsed.password:
            raise OpenAICompatibleError("REPOATLAS_LLM_BASE_URL must not contain embedded credentials.")
        self.base_url = raw_url
        self.api_key = api_key if api_key is not None else os.getenv("REPOATLAS_LLM_API_KEY", "")
        self.seed = seed
        self.max_tokens = max_tokens
        self._client = client or httpx.Client(timeout=timeout)
        self._owns_client = client is None

    def _headers(self) -> Dict[str, str]:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        return headers

    def generate(
        self,
        prompt: str,
        *,
        system: Optional[str] = None,
        tools: Optional[List[Dict[str, Any]]] = None,
        max_tokens: Optional[int] = None,
    ) -> LLMResponse:
        if not self.api_key:
            raise OpenAICompatibleError("Missing REPOATLAS_LLM_API_KEY for remote LLM endpoint.")

        messages: List[Dict[str, Any]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        payload: Dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": 0,
            "top_p": 1,
            "seed": self.seed,
            "max_tokens": max_tokens or self.max_tokens,
        }
        if tools:
            payload["tools"] = tools

        started = time.perf_counter()
        try:
            response = self._client.post(
                f"{self.base_url}/chat/completions",
                headers=self._headers(),
                json=payload,
            )
            response.raise_for_status()
            data = response.json()
        except httpx.HTTPStatusError as exc:
            logger.warning("Remote LLM HTTP %s for model %s", exc.response.status_code, self.model)
            raise OpenAICompatibleError(
                f"Remote LLM returned HTTP {exc.response.status_code} for model '{self.model}'."
            ) from exc
        except httpx.TimeoutException as exc:
            raise OpenAICompatibleError(
                f"Remote LLM request timed out for model '{self.model}'."
            ) from exc
        except httpx.HTTPError as exc:
            logger.warning("Cannot reach remote LLM endpoint: %s", exc)
            raise OpenAICompatibleError(
                f"Cannot reach remote LLM endpoint for model '{self.model}'."
            ) from exc

        elapsed = time.perf_counter() - started
        choices = data.get("choices") or []
        message = (choices[0].get("message") or {}) if choices else {}
        text = (message.get("content") or "").strip()
        usage = data.get("usage") or {}
        prompt_details = usage.get("prompt_tokens_details") or {}
        cached_tokens = prompt_details.get("cached_tokens")

        return LLMResponse(
            text=text,
            prompt_token_count=usage.get("prompt_tokens"),
            completion_token_count=usage.get("completion_tokens"),
            cached_prompt_tokens=cached_tokens,
            elapsed_seconds=elapsed,
            tool_calls=_parse_tool_calls(message.get("tool_calls") or []),
            model=data.get("model") or self.model,
        )

    def health_check(self) -> bool:
        if not self.api_key or not self.base_url:
            return False
        try:
            response = self._client.get(
                f"{self.base_url}/models",
                headers=self._headers(),
                timeout=10.0,
            )
            return response.status_code == 200
        except httpx.HTTPError:
            return False

    def close(self) -> None:
        if self._owns_client:
            self._client.close()

    def _build_payload(
        self,
        prompt: str,
        *,
        system: Optional[str] = None,
        tools: Optional[List[Dict[str, Any]]] = None,
        max_tokens: Optional[int] = None,
        stream: bool = False,
    ) -> Dict[str, Any]:
        messages: List[Dict[str, Any]] = []
        if system:
            messages.append({"role": "system", "content": system})
        messages.append({"role": "user", "content": prompt})

        payload: Dict[str, Any] = {
            "model": self.model,
            "messages": messages,
            "temperature": 0,
            "top_p": 1,
            "seed": self.seed,
            "max_tokens": max_tokens or self.max_tokens,
        }
        if tools:
            payload["tools"] = tools
        if stream:
            payload["stream"] = True
            payload["stream_options"] = {"include_usage": True}
        return payload

    async def generate_async(
        self,
        async_client: httpx.AsyncClient,
        prompt: str,
        *,
        system: Optional[str] = None,
        max_tokens: Optional[int] = None,
    ) -> LLMResponse:
        """Non-blocking pooled HTTP completion using a shared ``httpx.AsyncClient``."""
        if not self.api_key:
            raise OpenAICompatibleError("Missing REPOATLAS_LLM_API_KEY for remote LLM endpoint.")
        payload = self._build_payload(prompt, system=system, max_tokens=max_tokens, stream=False)
        started = time.perf_counter()
        try:
            response = await async_client.post(
                f"{self.base_url}/chat/completions",
                headers=self._headers(),
                json=payload,
            )
            response.raise_for_status()
            data = response.json()
        except httpx.HTTPStatusError as exc:
            logger.warning("Async remote LLM HTTP %s for model %s", exc.response.status_code, self.model)
            raise OpenAICompatibleError(
                f"Remote LLM returned HTTP {exc.response.status_code} for model '{self.model}'."
            ) from exc
        except httpx.TimeoutException as exc:
            raise OpenAICompatibleError(f"Remote LLM request timed out for model '{self.model}'.") from exc
        except httpx.HTTPError as exc:
            logger.warning("Cannot reach async remote LLM endpoint: %s", exc)
            raise OpenAICompatibleError(f"Cannot reach remote LLM endpoint for model '{self.model}'.") from exc

        elapsed = time.perf_counter() - started
        choices = data.get("choices") or []
        message = (choices[0].get("message") or {}) if choices else {}
        usage = data.get("usage") or {}
        prompt_details = usage.get("prompt_tokens_details") or {}
        return LLMResponse(
            text=(message.get("content") or "").strip(),
            prompt_token_count=usage.get("prompt_tokens"),
            completion_token_count=usage.get("completion_tokens"),
            cached_prompt_tokens=prompt_details.get("cached_tokens"),
            elapsed_seconds=elapsed,
            tool_calls=_parse_tool_calls(message.get("tool_calls") or []),
            model=data.get("model") or self.model,
        )

    async def stream_async(
        self,
        async_client: httpx.AsyncClient,
        prompt: str,
        *,
        system: Optional[str] = None,
        max_tokens: Optional[int] = None,
    ) -> AsyncIterator[Dict[str, Any]]:
        """Stream token deltas over a pooled ``httpx.AsyncClient`` with usage capture."""
        if not self.api_key:
            raise OpenAICompatibleError("Missing REPOATLAS_LLM_API_KEY for remote LLM endpoint.")

        payload = self._build_payload(prompt, system=system, max_tokens=max_tokens, stream=True)
        async with async_client.stream(
            "POST",
            f"{self.base_url}/chat/completions",
            headers=self._headers(),
            json=payload,
        ) as response:
            if response.status_code != 200:
                await response.aread()
                logger.warning("Remote LLM stream HTTP %s for model %s", response.status_code, self.model)
                raise OpenAICompatibleError(
                    f"Remote LLM returned HTTP {response.status_code} for model '{self.model}'."
                )

            usage_data: Optional[Dict[str, Any]] = None
            model_name = self.model
            async for raw_line in response.aiter_lines():
                line = raw_line.strip()
                if not line or line.startswith(":"):
                    continue
                if line == "data: [DONE]":
                    break
                if not line.startswith("data: "):
                    continue
                raw_json = line[6:]
                try:
                    chunk = json.loads(raw_json)
                except json.JSONDecodeError:
                    continue

                if chunk.get("model"):
                    model_name = str(chunk["model"])
                choices = chunk.get("choices") or []
                if choices:
                    delta = choices[0].get("delta") or {}
                    piece = delta.get("content")
                    if piece:
                        yield {"type": "delta", "text": piece}
                if chunk.get("usage"):
                    usage_data = chunk["usage"]

            prompt_details = (usage_data or {}).get("prompt_tokens_details") or {}
            yield {
                "type": "usage",
                "model": model_name,
                "prompt_tokens": (usage_data or {}).get("prompt_tokens"),
                "completion_tokens": (usage_data or {}).get("completion_tokens"),
                "cached_prompt_tokens": prompt_details.get("cached_tokens"),
            }


def _parse_tool_calls(raw_calls: List[Dict[str, Any]]) -> List[ToolCall]:
    parsed: List[ToolCall] = []
    for call in raw_calls:
        fn = call.get("function") or {}
        name = fn.get("name")
        if not name:
            continue
        raw_args = fn.get("arguments")
        if isinstance(raw_args, str):
            try:
                args = json.loads(raw_args) if raw_args.strip() else {}
            except json.JSONDecodeError:
                args = {}
        elif isinstance(raw_args, dict):
            args = raw_args
        else:
            args = {}
        parsed.append(ToolCall(name=str(name), arguments=args))
    return parsed
