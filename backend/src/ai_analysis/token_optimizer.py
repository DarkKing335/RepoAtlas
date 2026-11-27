"""Token efficiency, context compression, prefix-cache layout, and observability.

Implements five layered cost/token controls for RepoAtlas AI endpoints:
1. Canonical immutable prompt prefixes (friendly to provider KV prefix caching).
2. AST + Knowledge Graph context compression with hard ``count_tokens`` budgets.
3. Exact + identifier-safe semantic response caching (0 tokens on repeat queries).
4. Complexity-based tiered routing (0-token deterministic path for pure facts).
5. Per-analysis token accounting and baseline-vs-actual savings telemetry.
"""

from __future__ import annotations

import hashlib
import re
import threading
import time
from collections import Counter, OrderedDict
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Sequence, Set, Tuple

from ai_analysis.tokens import count_tokens
from knowledge_graph.query import GraphQuery

if TYPE_CHECKING:
    from ai_analysis.hybrid_retriever import HybridCodeRetriever

_WORD_RE = re.compile(r"[A-Za-z0-9_]+")
_CODE_IDENT_RE = re.compile(
    r"\b[A-Z][a-z0-9]+[A-Z][A-Za-z0-9_]*\b|\b[a-z_][a-zA-Z0-9_]*\.[A-Za-z_][\w.]*\b|\b[a-z]+_[a-z0-9_]+\b"
)

_SIMPLE_FACT_PATTERNS = (
    re.compile(r"^\s*(how many|count|list|what languages|what frameworks|build tools|test commands)\b", re.I),
    re.compile(r"^\s*(bao nhiêu|liệt kê|ngôn ngữ nào|framework nào|công cụ build|chạy test)\b", re.I),
    re.compile(r"^\s*(where is|which line|what line|dòng nào|ở file nào)\b", re.I),
)

_SYSTEM_DESIGN_PATTERNS = (
    re.compile(
        r"\b(system design|architecture|scalab|bottleneck|c4|container|microservice|"
        r"trade.?off|adr|decoupl|resilien|fault|load|cache|database|security|"
        r"data flow|sequence|deploy|k8s|cloud|thiết kế|kiến trúc|mở rộng|chịu tải|tối ưu)\b",
        re.I,
    ),
)


def normalize_query(text: str) -> str:
    """Normalize whitespace and casing for deterministic cache keys."""
    tokens = _WORD_RE.findall((text or "").lower())
    return " ".join(tokens)


def extract_code_identifiers(text: str) -> Set[str]:
    """Extract CamelCase / dotted identifiers that must match on semantic cache hits."""
    return {m.group(0).lower() for m in _CODE_IDENT_RE.finditer(text or "")}


def classify_query_route(query: str, *, use_llm: bool = True) -> str:
    """Route a query to ``structural_only``, ``compact_llm``, or ``architect_llm``."""
    if not use_llm:
        return "structural_only"

    cleaned = (query or "").strip()
    if not cleaned:
        return "structural_only"

    for pat in _SYSTEM_DESIGN_PATTERNS:
        if pat.search(cleaned):
            return "architect_llm"

    if len(cleaned) <= 100:
        for pat in _SIMPLE_FACT_PATTERNS:
            if pat.search(cleaned):
                return "structural_only"

    return "compact_llm"


def estimate_naive_baseline_tokens(
    payload: Dict[str, Any],
    *,
    query: str = "",
    expected_completion_tokens: int = 450,
) -> int:
    """Estimate what an uncompressed full-context LLM prompt would consume.

    Measures the token size of sending raw repository files, full symbol tables,
    graph edges, and all summaries in a naive prompt, bounded to a realistic
    context-window ceiling (16,000 tokens) for fair savings reporting.
    """
    repo = payload.get("repository", {})
    symbols = payload.get("symbols", [])
    edges = payload.get("graph", {}).get("edges", [])
    summaries = payload.get("summaries", [])
    sections = payload.get("sections", {})

    # Estimate from actual payload items (without serializing multi-MB JSON every call)
    sym_tokens = sum(
        count_tokens(
            f"{s.get('fully_qualified_name', '')} {s.get('kind', '')} "
            f"{s.get('file_path', '')} {s.get('docstring') or ''}",
            apply_margin=False,
        )
        for s in symbols[:120]
    )
    if len(symbols) > 120 and symbols[:120]:
        avg_sym = sym_tokens / 120
        sym_tokens = int(avg_sym * len(symbols))

    edge_tokens = min(len(edges), 400) * 14
    summary_tokens = sum(count_tokens(s.get("summary", ""), apply_margin=False) for s in summaries[:80])
    section_tokens = sum(count_tokens(sec.get("body", ""), apply_margin=False) for sec in sections.values())
    overhead = 350 + count_tokens(query, apply_margin=False) + count_tokens(str(repo), apply_margin=False)

    naive_input = min(16000, max(1200, overhead + sym_tokens + edge_tokens + summary_tokens + section_tokens))
    return naive_input + expected_completion_tokens


@dataclass
class CompressedContext:
    """Compact, prefix-cache-ordered prompt payload plus accounting metadata."""

    repo_prefix: str
    query_slice: str
    citations: List[str]
    prompt_tokens_estimated: int
    baseline_tokens_estimated: int
    compression_ratio: float


class ContextCompressor:
    """Builds prefix-cache-friendly, token-budgeted context from AST + Knowledge Graph."""

    @staticmethod
    def build_canonical_repo_digest(
        payload: Dict[str, Any],
        graph_query: GraphQuery,
        *,
        budget: int = 550,
    ) -> str:
        """Build an immutable, canonically sorted repo architecture header.

        Because this string depends *only* on the analyzed repository (never on
        timestamps, request IDs, or the current user question), it forms a stable
        prefix across all LLM calls for the same ``analysis_id``.
        """
        repo = payload.get("repository", {})
        sections = payload.get("sections", {})
        tech_facts = sections.get("tech", {}).get("facts", {})
        arch_facts = sections.get("architecture", {}).get("facts", {})
        graph = payload.get("graph", {})
        nodes = graph.get("nodes", [])
        edges = graph.get("edges", [])

        languages = ", ".join(sorted(repo.get("languages") or [])) or "unknown"
        frameworks = ", ".join(sorted(tech_facts.get("frameworks") or [])) or "none"
        build_tools = ", ".join(sorted(tech_facts.get("build_tools") or [])) or "none"
        modules = ", ".join(sorted(arch_facts.get("modules") or [])) or "single-module"
        containers = ", ".join(sorted(arch_facts.get("containers") or [])) or "none"
        layers = ", ".join(sorted(arch_facts.get("layers") or [])) or "unlayered"

        lines: List[str] = [
            f"REPO:{repo.get('name', 'unknown')} | langs:[{languages}] | fw:[{frameworks}] | build:[{build_tools}]",
            f"STATS:files={repo.get('total_files', 0)},symbols={repo.get('total_symbols', 0)},nodes={len(nodes)},edges={len(edges)}",
            f"TOPOLOGY:modules=[{modules}] | containers=[{containers}] | layers=[{layers}]",
        ]

        # Layer member summary (sorted)
        layer_lines: List[str] = []
        for k in sorted(arch_facts):
            if k.startswith("layer:") and arch_facts[k]:
                layer_name = k.split(":", 1)[1]
                members = ", ".join(m.split(".")[-1] for m in sorted(arch_facts[k])[:8])
                layer_lines.append(f"  {layer_name}: {members}")
        if layer_lines:
            lines.append("LAYERS:")
            lines.extend(layer_lines[:6])

        # Compute Knowledge Graph hub nodes (by total degree on type/callable nodes)
        degree: Counter[str] = Counter()
        dep_edges: List[Tuple[str, str, str]] = []
        for e in edges:
            src, dst, kind = e.get("source", ""), e.get("target", ""), e.get("kind", "")
            degree[src] += 1
            degree[dst] += 1
            if kind in {"calls", "extends", "implements", "uses_field", "instantiates"}:
                dep_edges.append((src, kind, dst))

        type_nodes = [
            n for n in nodes
            if n.get("type") in {"class", "interface", "enum", "struct", "record"}
        ]
        type_nodes.sort(key=lambda n: (-degree.get(n["id"], 0), n["id"]))

        if type_nodes:
            hub_parts = []
            for n in type_nodes[:10]:
                rng = n.get("range") or {}
                l_info = f"L{rng['start_line']}-{rng['end_line']}" if rng.get("start_line") else ""
                hub_parts.append(f"{n.get('name')}({n.get('type')},{l_info},deg={degree[n['id']]})")
            lines.append("HUBS: " + "; ".join(hub_parts))

        if dep_edges:
            dep_edges_sorted = sorted(set(dep_edges))[:18]
            edge_strs = [
                f"{s.split('.')[-1]}-[{k}]->{t.split('.')[-1]}"
                for s, k, t in dep_edges_sorted
            ]
            lines.append("DEP_EDGES: " + "; ".join(edge_strs))

        # Fit strictly within budget by trimming trailing detail lines
        while len(lines) > 3 and count_tokens("\n".join(lines)) > budget:
            lines.pop()

        return "\n".join(lines)

    @staticmethod
    def compress_for_query(
        payload: Dict[str, Any],
        graph_query: GraphQuery,
        repo_digest: str,
        query: str,
        *,
        slice_budget: int = 480,
        max_symbols: int = 8,
        retriever: Optional["HybridCodeRetriever"] = None,
    ) -> CompressedContext:
        """Select and compress only the symbols + 1-hop graph context needed for *query*."""
        q_lower = (query or "").lower()
        q_tokens = [t for t in _WORD_RE.findall(q_lower) if len(t) >= 2]
        symbols = payload.get("symbols", [])
        summaries_by_id = {s.get("node_id"): s.get("summary") for s in payload.get("summaries", [])}

        selected: List[Dict[str, Any]] = []
        if retriever is not None:
            selected = [hit.symbol for hit in retriever.retrieve(query, top_k=max_symbols)]

        if not selected:
            scored: List[Tuple[int, Dict[str, Any]]] = []
            for sym in symbols:
                name = (sym.get("name") or "").lower()
                fqn = (sym.get("fully_qualified_name") or "").lower()
                fpath = (sym.get("file_path") or "").lower()
                doc = (sym.get("docstring") or "").lower()
                score = 0
                for tok in q_tokens:
                    if tok == name:
                        score += 10
                    elif tok in name:
                        score += 5
                    elif tok in fqn or tok in fpath:
                        score += 3
                    elif tok in doc:
                        score += 1
                if sym.get("kind") in {"class", "interface", "record", "struct"}:
                    score += 1
                if score > 0:
                    scored.append((score, sym))

            scored.sort(key=lambda item: (-item[0], item[1].get("fully_qualified_name", "")))
            selected = [s for _, s in scored[:max_symbols]]

        # If no specific keyword match (e.g. broad system design prompt), pick top types
        if not selected:
            types = [s for s in symbols if s.get("kind") in {"class", "interface", "record", "struct"}]
            types.sort(key=lambda s: s.get("fully_qualified_name", ""))
            selected = types[:max_symbols]

        slice_lines: List[str] = ["RELEVANT_CONTEXT:"]
        citations: List[str] = []
        for sym in selected:
            fqn = sym.get("fully_qualified_name") or sym.get("name", "")
            citations.append(fqn)
            rng = sym.get("range") or {}
            line_tag = f"L{rng['start_line']}-{rng['end_line']}" if rng.get("start_line") else "L?"
            annos = ",".join(f"@{a.get('name')}" for a in (sym.get("annotations") or []) if a.get("name"))
            anno_tag = f"[{annos}]" if annos else ""
            entry = f"- {sym.get('kind', 'sym').upper()} {fqn} ({sym.get('file_path', '')}:{line_tag}) {anno_tag}".strip()

            # Add 1-hop dependency neighbors concisely
            sym_id = sym.get("symbol_id")
            if sym_id and sym_id in graph_query.nodes:
                try:
                    deps = graph_query.dependencies(sym_id)
                    if deps.edges:
                        rel_names = [f"{e.kind}:{e.target.split('.')[-1]}" for e in deps.edges[:4]]
                        entry += " -> " + ", ".join(rel_names)
                except Exception:
                    pass

            summ = summaries_by_id.get(sym_id)
            if summ:
                entry += f" | {summ[:110]}"

            candidate = "\n".join(slice_lines + [entry])
            if count_tokens(candidate) > slice_budget:
                break
            slice_lines.append(entry)

        # Include matching section snippets if budget allows
        for key, sec in payload.get("sections", {}).items():
            if key in q_lower or any(tok in key for tok in q_tokens):
                snippet = f"SECTION[{key}]: {(sec.get('body') or '')[:240]}"
                if count_tokens("\n".join(slice_lines + [snippet])) <= slice_budget:
                    slice_lines.append(snippet)

        query_slice = "\n".join(slice_lines)
        prompt_tokens_est = count_tokens(repo_digest) + count_tokens(query_slice) + count_tokens(query) + 140
        baseline_est = estimate_naive_baseline_tokens(payload, query=query)
        ratio = round(baseline_est / max(prompt_tokens_est, 1), 2)

        return CompressedContext(
            repo_prefix=repo_digest,
            query_slice=query_slice,
            citations=citations,
            prompt_tokens_estimated=prompt_tokens_est,
            baseline_tokens_estimated=baseline_est,
            compression_ratio=ratio,
        )


@dataclass
class _CacheEntry:
    key: str
    analysis_id: str
    namespace: str
    norm_tokens: Set[str]
    identifiers: Set[str]
    payload: Dict[str, Any]
    created_at: float


class TokenEfficiencyCache:
    """Thread-safe exact + semantic response cache to eliminate duplicate LLM calls."""

    def __init__(self, max_entries: int = 256, ttl_seconds: float = 3600.0):
        self.max_entries = max_entries
        self.ttl_seconds = ttl_seconds
        self._entries: "OrderedDict[str, _CacheEntry]" = OrderedDict()
        self._lock = threading.Lock()

    @staticmethod
    def make_key(analysis_id: str, namespace: str, query: str, extra: str = "") -> str:
        raw = f"{analysis_id}|{namespace}|{normalize_query(query)}|{extra.strip().lower()}"
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()

    def get(
        self,
        analysis_id: str,
        namespace: str,
        query: str,
        *,
        extra: str = "",
        semantic_threshold: float = 0.85,
    ) -> Optional[Dict[str, Any]]:
        now = time.time()
        exact_key = self.make_key(analysis_id, namespace, query, extra)
        q_norm = normalize_query(query)
        q_tokens = set(q_norm.split())
        q_idents = extract_code_identifiers(query)

        with self._lock:
            self._prune_expired(now)
            if exact_key in self._entries:
                self._entries.move_to_end(exact_key)
                return dict(self._entries[exact_key].payload)

            if not q_tokens:
                return None

            best_score = 0.0
            best_entry: Optional[_CacheEntry] = None
            for entry in self._entries.values():
                if entry.analysis_id != analysis_id or entry.namespace != f"{namespace}:{extra.strip().lower()}":
                    continue
                # Never match if the user asks about a different code symbol/class
                if q_idents != entry.identifiers:
                    continue
                union = q_tokens | entry.norm_tokens
                if not union:
                    continue
                jaccard = len(q_tokens & entry.norm_tokens) / len(union)
                if jaccard >= semantic_threshold and jaccard > best_score:
                    best_score = jaccard
                    best_entry = entry

            if best_entry is not None:
                self._entries.move_to_end(best_entry.key)
                return dict(best_entry.payload)
        return None

    def set(
        self,
        analysis_id: str,
        namespace: str,
        query: str,
        payload: Dict[str, Any],
        *,
        extra: str = "",
    ) -> None:
        now = time.time()
        exact_key = self.make_key(analysis_id, namespace, query, extra)
        q_tokens = set(normalize_query(query).split())
        q_idents = extract_code_identifiers(query)
        ns_tag = f"{namespace}:{extra.strip().lower()}"

        with self._lock:
            self._entries[exact_key] = _CacheEntry(
                key=exact_key,
                analysis_id=analysis_id,
                namespace=ns_tag,
                norm_tokens=q_tokens,
                identifiers=q_idents,
                payload=dict(payload),
                created_at=now,
            )
            self._entries.move_to_end(exact_key)
            while len(self._entries) > self.max_entries:
                self._entries.popitem(last=False)

    def invalidate_analysis(self, analysis_id: str) -> None:
        with self._lock:
            for k in [k for k, v in self._entries.items() if v.analysis_id == analysis_id]:
                self._entries.pop(k, None)

    def _prune_expired(self, now: float) -> None:
        expired = [k for k, v in self._entries.items() if (now - v.created_at) > self.ttl_seconds]
        for k in expired:
            self._entries.pop(k, None)


@dataclass
class TokenEvent:
    endpoint: str
    strategy: str
    model: str
    prompt_tokens: int
    completion_tokens: int
    cached_prompt_tokens: int
    baseline_tokens: int
    cache_hit: bool
    timestamp: float = field(default_factory=time.time)

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    @property
    def saved_tokens(self) -> int:
        return max(0, self.baseline_tokens - self.total_tokens)


class TokenLedger:
    """Tracks per-analysis token consumption and realized savings."""

    def __init__(self) -> None:
        self._events: List[TokenEvent] = []
        self._lock = threading.Lock()

    def record(
        self,
        *,
        endpoint: str,
        strategy: str,
        model: str,
        prompt_tokens: int,
        completion_tokens: int,
        baseline_tokens: int,
        cached_prompt_tokens: int = 0,
        cache_hit: bool = False,
    ) -> Dict[str, Any]:
        ev = TokenEvent(
            endpoint=endpoint,
            strategy=strategy,
            model=model,
            prompt_tokens=max(0, int(prompt_tokens)),
            completion_tokens=max(0, int(completion_tokens)),
            cached_prompt_tokens=max(0, int(cached_prompt_tokens)),
            baseline_tokens=max(0, int(baseline_tokens)),
            cache_hit=cache_hit,
        )
        with self._lock:
            self._events.append(ev)
            if len(self._events) > 100:
                self._events = self._events[-100:]

        savings_pct = round((ev.saved_tokens / ev.baseline_tokens) * 100, 1) if ev.baseline_tokens else 0.0
        return {
            "prompt_tokens": ev.prompt_tokens,
            "completion_tokens": ev.completion_tokens,
            "total_tokens": ev.total_tokens,
            "cached_prompt_tokens": ev.cached_prompt_tokens,
            "baseline_tokens": ev.baseline_tokens,
            "saved_tokens": ev.saved_tokens,
            "savings_percent": savings_pct,
            "cache_hit": ev.cache_hit,
            "strategy": ev.strategy,
        }

    def summary(self) -> Dict[str, Any]:
        with self._lock:
            events = list(self._events)

        total_requests = len(events)
        cache_hits = sum(1 for e in events if e.cache_hit)
        structural_hits = sum(1 for e in events if e.strategy == "structural-zero-token")
        llm_calls = total_requests - cache_hits - structural_hits
        prompt_tokens = sum(e.prompt_tokens for e in events)
        completion_tokens = sum(e.completion_tokens for e in events)
        cached_prompt_tokens = sum(e.cached_prompt_tokens for e in events)
        total_used = prompt_tokens + completion_tokens
        baseline = sum(e.baseline_tokens for e in events)
        saved = max(0, baseline - total_used)
        savings_pct = round((saved / baseline) * 100, 1) if baseline else 0.0

        return {
            "total_requests": total_requests,
            "llm_calls": max(0, llm_calls),
            "cache_hits": cache_hits,
            "structural_zero_token_hits": structural_hits,
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "cached_prompt_tokens": cached_prompt_tokens,
            "total_tokens_used": total_used,
            "baseline_tokens": baseline,
            "tokens_saved": saved,
            "savings_percent": savings_pct,
            "recent_events": [
                {
                    "endpoint": e.endpoint,
                    "strategy": e.strategy,
                    "model": e.model,
                    "total_tokens": e.total_tokens,
                    "baseline_tokens": e.baseline_tokens,
                    "saved_tokens": e.saved_tokens,
                    "cache_hit": e.cache_hit,
                }
                for e in events[-10:][::-1]
            ],
        }
