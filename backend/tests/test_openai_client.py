"""Unit tests for the OpenAI-compatible remote LLM client."""

from __future__ import annotations

import json
import httpx

from ai_analysis.llm.openai_compatible import (
    DEFAULT_OPENAI_MODEL,
    OpenAICompatibleClient,
)


def test_openai_compatible_generate_and_usage():
    captured = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["url"] = str(request.url)
        captured["auth"] = request.headers.get("Authorization")
        captured["body"] = json.loads(request.content.decode("utf-8"))
        return httpx.Response(
            200,
            json={
                "model": DEFAULT_OPENAI_MODEL,
                "choices": [
                    {
                        "message": {
                            "role": "assistant",
                            "content": "Summary of PaymentProcessor.",
                            "tool_calls": [
                                {
                                    "id": "call_1",
                                    "type": "function",
                                    "function": {
                                        "name": "read_source_range",
                                        "arguments": '{"file_path": "A.java", "start_line": 1, "end_line": 5}',
                                    },
                                }
                            ],
                        }
                    }
                ],
                "usage": {"prompt_tokens": 120, "completion_tokens": 15},
            },
        )

    transport = httpx.MockTransport(handler)
    with httpx.Client(transport=transport) as http_client:
        client = OpenAICompatibleClient(
            model=DEFAULT_OPENAI_MODEL,
            base_url="https://api.tokenfactory.nebius.com/v1/",
            api_key="test-secret-key",
            client=http_client,
        )
        resp = client.generate("Summarize this class", system="Be concise", max_tokens=200)

    assert captured["url"] == "https://api.tokenfactory.nebius.com/v1/chat/completions"
    assert captured["auth"] == "Bearer test-secret-key"
    assert captured["body"]["model"] == DEFAULT_OPENAI_MODEL
    assert captured["body"]["temperature"] == 0
    assert captured["body"]["seed"] == 42
    assert resp.text == "Summary of PaymentProcessor."
    assert resp.prompt_token_count == 120
    assert resp.completion_token_count == 15
    assert resp.requested_tools
    assert resp.tool_calls[0].name == "read_source_range"
    assert resp.tool_calls[0].arguments["start_line"] == 1
