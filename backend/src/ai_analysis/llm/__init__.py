"""Language model clients (ADR-006 — optional local or remote LLM)."""

from __future__ import annotations

from ai_analysis.llm.base import LLMClient, LLMResponse, ToolCall
from ai_analysis.llm.null import NullLLMClient
from ai_analysis.llm.ollama import OllamaClient
from ai_analysis.llm.openai_compatible import OpenAICompatibleClient

__all__ = [
    "LLMClient",
    "LLMResponse",
    "ToolCall",
    "NullLLMClient",
    "OllamaClient",
    "OpenAICompatibleClient",
]
