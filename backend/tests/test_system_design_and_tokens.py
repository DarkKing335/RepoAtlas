"""Tests for System Design AI, token compression, prefix/response caching, and API endpoints."""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional

from fastapi.testclient import TestClient

from ai_analysis.llm.base import LLMClient, LLMResponse
from ai_analysis.system_design import SystemDesignAnalyzer
from ai_analysis.token_optimizer import (
    ContextCompressor,
    TokenEfficiencyCache,
    TokenLedger,
    classify_query_route,
)
from api import app


class _MockArchitectLLM(LLMClient):
    name = "mock-architect"
    enabled = True

    def __init__(self, payload: Optional[Dict[str, Any]] = None, *, fail: bool = False):
        self.calls: List[Dict[str, Any]] = []
        self.payload = payload
        self.fail = fail

    def generate(
        self,
        prompt: str,
        *,
        system: Optional[str] = None,
        tools: Optional[List[Dict[str, Any]]] = None,
        max_tokens: Optional[int] = None,
    ) -> LLMResponse:
        self.calls.append({"prompt": prompt, "system": system, "max_tokens": max_tokens})
        if self.fail:
            raise RuntimeError("Simulated upstream LLM outage")
        data = self.payload or {
            "architecture_style": "Modular Multi-Container Service",
            "summary": "Billing and Identity modules are cleanly isolated with InvoiceRenderer and UserService hubs.",
            "risks_and_recommendations": [
                {
                    "severity": "MEDIUM",
                    "area": "Async Decoupling",
                    "finding": "PaymentProcessor calls PaymentGateway synchronously.",
                    "recommendation": "Introduce outbox/retry queue around PaymentGateway.charge.",
                    "impact": "Higher fault tolerance",
                }
            ],
            "adrs": [
                {
                    "id": "ADR-101",
                    "title": "Isolate Billing and Identity Containers",
                    "status": "Accepted",
                    "context": "Separate Maven and .NET units exist.",
                    "decision": "Keep bounded contexts decoupled via explicit APIs.",
                    "consequences": "Independent scaling and deployments.",
                }
            ],
            "deployment_blueprint": {
                "topology": "API Gateway -> billing + identity containers -> Postgres",
                "scaling_strategy": "HPA on CPU 70% and p95 latency",
                "caching_and_data": "Redis cache-aside on UserService lookups",
                "observability": "OpenTelemetry traces + structured JSON logs",
            },
        }
        return LLMResponse(
            text=json.dumps(data),
            prompt_token_count=340,
            completion_token_count=160,
            cached_prompt_tokens=210,
            model="Qwen/Qwen3-30B-A3B-Instruct-2507",
        )


def test_query_routing_and_semantic_cache_safety():
    assert classify_query_route("How many files are in this repo?", use_llm=True) == "structural_only"
    assert classify_query_route("bao nhiêu file?", use_llm=True) == "structural_only"
    assert classify_query_route("What is the scalability bottleneck?", use_llm=True) == "architect_llm"
    assert classify_query_route("Explain InvoiceRenderer", use_llm=True) == "compact_llm"
    assert classify_query_route("Explain InvoiceRenderer", use_llm=False) == "structural_only"

    cache = TokenEfficiencyCache()
    cache.set("a1", "chat", "Explain scalability in InvoiceRenderer", {"answer": "billing renderer"})

    # Same identifier + high overlap -> semantic cache hit
    hit = cache.get("a1", "chat", "scalability in InvoiceRenderer explain")
    assert hit is not None
    assert hit["answer"] == "billing renderer"

    # Different code identifier -> MUST NOT hit cache
    miss = cache.get("a1", "chat", "Explain scalability in UserService")
    assert miss is None


def test_token_ledger_metrics():
    ledger = TokenLedger()
    m1 = ledger.record(
        endpoint="system_design",
        strategy="prefix-cache+ast-digest",
        model="Qwen3-30B",
        prompt_tokens=300,
        completion_tokens=150,
        cached_prompt_tokens=180,
        baseline_tokens=3000,
        cache_hit=False,
    )
    assert m1["total_tokens"] == 450
    assert m1["saved_tokens"] == 2550
    assert m1["savings_percent"] == 85.0

    m2 = ledger.record(
        endpoint="system_design",
        strategy="response-cache-hit",
        model="Qwen3-30B",
        prompt_tokens=0,
        completion_tokens=0,
        baseline_tokens=3000,
        cache_hit=True,
    )
    assert m2["total_tokens"] == 0
    summary = ledger.summary()
    assert summary["total_requests"] == 2
    assert summary["cache_hits"] == 1
    assert summary["llm_calls"] == 1
    assert summary["total_tokens_used"] == 450
    assert summary["tokens_saved"] == 5550


def test_system_design_endpoints_structural_and_cached_llm(monkeypatch):
    monkeypatch.setenv("REPOATLAS_LLM_API_KEY", "")
    monkeypatch.setenv("REPOATLAS_LLM_PROVIDER", "")

    with TestClient(app) as client:
        analyze_res = client.post("/api/analyze", json={"target": "demo", "use_llm": False})
        assert analyze_res.status_code == 200
        payload = analyze_res.json()
        analysis_id = payload["analysis_id"]

        # 1. Structural System Design (0 LLM tokens)
        sd_struct = client.post(
            "/api/system-design",
            json={"analysis_id": analysis_id, "focus": "full", "use_llm": False, "language": "vi"},
        )
        assert sd_struct.status_code == 200
        body = sd_struct.json()
        assert body["mode"] == "structural"
        assert body["cached"] is False
        assert body["token_metrics"]["total_tokens"] == 0
        assert body["token_metrics"]["savings_percent"] == 100.0
        assert len(body["diagrams"]) >= 2
        assert any(d["id"] == "c4-container" and "flowchart" in d["mermaid"] for d in body["diagrams"])
        assert len(body["adrs"]) >= 2
        assert len(body["risks_and_recommendations"]) >= 1

        # 2. Structural simple chat short-circuits at 0 LLM tokens even if LLM is configured
        chat_fact = client.post(
            "/api/chat",
            json={"analysis_id": analysis_id, "question": "How many files are in this repo?"},
        )
        assert chat_fact.status_code == 200
        assert chat_fact.json()["mode"] == "grounded-retrieval"
        assert chat_fact.json()["token_metrics"]["total_tokens"] == 0

        # 3. Direct SystemDesignAnalyzer unit verification with mock LLM + fallback
        from api import _get_cached

        cached_entry = _get_cached(analysis_id)
        digest_a = ContextCompressor.build_canonical_repo_digest(cached_entry.payload, cached_entry.query_engine)
        digest_b = ContextCompressor.build_canonical_repo_digest(cached_entry.payload, cached_entry.query_engine)
        assert digest_a == digest_b  # Prefix-cache invariant

        mock_llm = _MockArchitectLLM()
        analyzer = SystemDesignAnalyzer(cached_entry.payload, cached_entry.query_engine, digest_a)
        enriched, usage = analyzer.generate(focus="scalability", use_llm=True, language="vi", llm=mock_llm)
        assert enriched["mode"].startswith("llm:")
        assert enriched["architecture_style"] == "Modular Multi-Container Service"
        assert usage["prompt_tokens"] == 340
        assert usage["completion_tokens"] == 160
        assert usage["cached_prompt_tokens"] == 210
        assert mock_llm.calls[0]["prompt"].startswith(f"<repo_context>\n{digest_a}")
        assert mock_llm.calls[0]["max_tokens"] <= 950

        # Truncated JSON recovery never leaks raw JSON into summary
        class _TruncatedLLM(LLMClient):
            name = "trunc"
            enabled = True

            def generate(self, prompt, *, system=None, tools=None, max_tokens=None):
                return LLMResponse(
                    text='{"architecture_style": "Clean Modular", "summary": "Recovered clean summary", "risks_and_recommendations": [{"severity": "HIGH"',
                    prompt_token_count=200,
                    completion_token_count=120,
                    model="trunc-model",
                )

        recovered, _ = analyzer.generate(focus="full", use_llm=True, language="vi", llm=_TruncatedLLM())
        assert recovered["architecture_style"] == "Clean Modular"
        assert recovered["summary"] == "Recovered clean summary"
        assert not recovered["summary"].lstrip().startswith("{")

        # Failing LLM falls back gracefully to structural blueprint
        failing_llm = _MockArchitectLLM(fail=True)
        fallback, fb_usage = analyzer.generate(focus="adr", use_llm=True, language="en", llm=failing_llm)
        assert fallback["mode"] == "structural"
        assert fb_usage["strategy"] == "structural-fallback"

        # 4. Token stats endpoint
        stats_res = client.get(f"/api/analyses/{analysis_id}/token-stats")
        assert stats_res.status_code == 200
        stats = stats_res.json()
        assert stats["analysis_id"] == analysis_id
        assert stats["digest_tokens"] > 0
        assert stats["naive_baseline_tokens"] > stats["digest_tokens"]
        assert stats["structural_zero_token_hits"] >= 2


def test_system_design_and_chat_response_cache_with_mock_api_llm(monkeypatch):
    import api as api_module

    mock_llm = _MockArchitectLLM()
    monkeypatch.setenv("REPOATLAS_LLM_API_KEY", "test-key")
    monkeypatch.setattr(api_module, "_build_llm_client", lambda _model: mock_llm)

    with TestClient(app) as client:
        analyze_res = client.post("/api/analyze", json={"target": "demo", "use_llm": False})
        analysis_id = analyze_res.json()["analysis_id"]

        # First LLM call -> executes model once
        r1 = client.post(
            "/api/system-design",
            json={"analysis_id": analysis_id, "focus": "c4", "use_llm": True, "language": "en"},
        )
        assert r1.status_code == 200
        d1 = r1.json()
        assert d1["cached"] is False
        assert d1["token_metrics"]["total_tokens"] == 500
        assert len(mock_llm.calls) == 1

        # Second identical call -> served from ResponseCache with 0 tokens!
        r2 = client.post(
            "/api/system-design",
            json={"analysis_id": analysis_id, "focus": "c4", "use_llm": True, "language": "en"},
        )
        assert r2.status_code == 200
        d2 = r2.json()
        assert d2["cached"] is True
        assert d2["token_metrics"]["total_tokens"] == 0
        assert d2["token_metrics"]["savings_percent"] == 100.0
        assert len(mock_llm.calls) == 1  # No second LLM call!

        # Chat LLM call -> compressed prompt + cached repeat
        c1 = client.post(
            "/api/chat",
            json={"analysis_id": analysis_id, "question": "Design scalability improvements for PaymentGateway"},
        )
        assert c1.status_code == 200
        assert c1.json()["cached"] is False
        assert len(mock_llm.calls) == 2

        c2 = client.post(
            "/api/chat",
            json={"analysis_id": analysis_id, "question": "Design scalability improvements for PaymentGateway"},
        )
        assert c2.status_code == 200
        assert c2.json()["cached"] is True
        assert c2.json()["token_metrics"]["total_tokens"] == 0
        assert len(mock_llm.calls) == 2


def test_hybrid_rrf_retriever_and_grounding_audit(monkeypatch):
    from ai_analysis.hybrid_retriever import HybridCodeRetriever, verify_grounding
    from api import _get_cached

    monkeypatch.setenv("REPOATLAS_LLM_API_KEY", "")
    with TestClient(app) as client:
        res = client.post("/api/analyze", json={"target": "demo", "use_llm": False})
        analysis_id = res.json()["analysis_id"]
        entry = _get_cached(analysis_id)

        retriever = HybridCodeRetriever(entry.payload, entry.query_engine)
        # Vietnamese query "thanh toán" should recall payment symbols via cross-lingual BM25 + Graph RRF
        vi_hits = retriever.retrieve("tối ưu xử lý thanh toán", top_k=5)
        assert vi_hits
        assert any("Payment" in h.symbol.get("name", "") or "Invoice" in h.symbol.get("name", "") for h in vi_hits)
        assert vi_hits[0].rrf_score > 0

        # Grounding verification detects real AST symbols vs invented names
        audit_clean = verify_grounding("Use `PaymentGateway` and `InvoiceRenderer`.", entry.payload)
        assert audit_clean["grounding_confidence"] == 1.0
        assert any("PaymentGateway" in c for c in audit_clean["verified_citations"])

        audit_mixed = verify_grounding("Call `PaymentGateway` via `NonExistentQuantumService`.", entry.payload)
        assert "NonExistentQuantumService" in audit_mixed["unverified_mentions"]
        assert audit_mixed["grounding_confidence"] < 1.0


def test_openai_client_async_streaming_with_usage():
    import asyncio
    import httpx
    from ai_analysis.llm.openai_compatible import OpenAICompatibleClient

    sse_body = (
        'data: {"model":"Qwen/Qwen3-30B-A3B-Instruct-2507","choices":[{"delta":{"content":"Hello "}}]}\n\n'
        'data: {"model":"Qwen/Qwen3-30B-A3B-Instruct-2507","choices":[{"delta":{"content":"World"}}]}\n\n'
        'data: {"model":"Qwen/Qwen3-30B-A3B-Instruct-2507","choices":[],"usage":{"prompt_tokens":120,"completion_tokens":18,"prompt_tokens_details":{"cached_tokens":90}}}\n\n'
        "data: [DONE]\n\n"
    ).encode("utf-8")

    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, content=sse_body, headers={"content-type": "text/event-stream"})

    async def _run():
        transport = httpx.MockTransport(handler)
        client = OpenAICompatibleClient(api_key="test-key", base_url="https://mock.local/v1")
        async with httpx.AsyncClient(transport=transport) as async_http:
            events = []
            async for ev in client.stream_async(async_http, "Hi", system="Sys", max_tokens=100):
                events.append(ev)
        client.close()
        return events

    events = asyncio.run(_run())
    deltas = [e["text"] for e in events if e["type"] == "delta"]
    usage = [e for e in events if e["type"] == "usage"][0]
    assert "".join(deltas) == "Hello World"
    assert usage["prompt_tokens"] == 120
    assert usage["completion_tokens"] == 18
    assert usage["cached_prompt_tokens"] == 90


def test_chat_sse_stream_endpoint(monkeypatch):
    import api as api_module

    class _StreamMockLLM:
        model = "Qwen/Qwen3-30B-A3B-Instruct-2507"

        async def stream_async(self, _async_http, _prompt, *, system=None, max_tokens=None):
            yield {"type": "delta", "text": "Use `PaymentGateway` "}
            yield {"type": "delta", "text": "with retry queue."}
            yield {
                "type": "usage",
                "model": self.model,
                "prompt_tokens": 250,
                "completion_tokens": 25,
                "cached_prompt_tokens": 140,
            }

        def close(self):
            pass

    monkeypatch.setenv("REPOATLAS_LLM_API_KEY", "test-key")
    monkeypatch.setattr(api_module, "_build_llm_client", lambda _m: _StreamMockLLM())

    with TestClient(app) as client:
        analyze_res = client.post("/api/analyze", json={"target": "demo", "use_llm": False})
        analysis_id = analyze_res.json()["analysis_id"]

        # First SSE stream -> live deltas + usage + grounding
        r1 = client.post(
            "/api/chat/stream",
            json={"analysis_id": analysis_id, "question": "How to scale PaymentGateway?"},
        )
        assert r1.status_code == 200
        assert "text/event-stream" in r1.headers["content-type"]
        assert "event: meta" in r1.text
        assert "event: delta" in r1.text
        assert "event: done" in r1.text
        assert "PaymentGateway" in r1.text
        assert '"ttft_ms"' in r1.text
        assert '"grounding_confidence": 1.0' in r1.text

        # Second SSE stream -> instant 0-token cache hit!
        r2 = client.post(
            "/api/chat/stream",
            json={"analysis_id": analysis_id, "question": "How to scale PaymentGateway?"},
        )
        assert r2.status_code == 200
        assert '"cached": true' in r2.text
        assert '"total_tokens": 0' in r2.text
