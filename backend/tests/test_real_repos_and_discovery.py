"""Tests for dynamic manifest dependency extraction, live GitHub discovery, and multi-repo switching."""

from __future__ import annotations

import os
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from ai_analysis.content import ContentGenerator, extract_readme_summary
from ai_analysis.ir_models import (
    ASTSymbolNode,
    AnnotationInfo,
    Language,
    RepositoryIndex,
    SourceRange,
    SymbolKind,
)
from ai_analysis.models import TaxonomyNode, TaxonomyTree, Tier
from api import _build_payload, app
from cli import _canonical_repo_name


def test_dynamic_manifest_dependency_extraction(tmp_path: Path):
    # Create synthetic Maven + .NET + Gradle manifests (no hardcoding!)
    (tmp_path / "pom.xml").write_text(
        """<project><dependencies>
            <dependency><groupId>org.springframework.boot</groupId><artifactId>spring-boot-starter-web</artifactId></dependency>
            <dependency><groupId>com.acme.custom</groupId><artifactId>custom-ledger-sdk</artifactId></dependency>
            <dependency><groupId>${project.groupId}</groupId><artifactId>${project.artifactId}</artifactId></dependency>
        </dependencies></project>""",
        encoding="utf-8",
    )
    (tmp_path / "Billing.csproj").write_text(
        """<Project Sdk="Microsoft.NET.Sdk">
            <ItemGroup>
                <PackageReference Include="MediatR" Version="12.2.0" />
                <PackageReference Include="Vendor.CustomTelemetry" Version="1.0.0" />
            </ItemGroup>
        </Project>""",
        encoding="utf-8",
    )
    (tmp_path / "build.gradle.kts").write_text(
        'dependencies {\n  implementation("io.ktor:ktor-server-core:2.3.0")\n  implementation("io.ktor:ktor-client:${ktorVersion}")\n}',
        encoding="utf-8",
    )

    index = RepositoryIndex(repository_name="polyglot", repository_path=str(tmp_path))
    tree = TaxonomyTree(
        repository_name="polyglot",
        repository_path=str(tmp_path),
        provider="heuristic",
        root=TaxonomyNode(
            node_id="repo:polyglot",
            tier=Tier.REPOSITORY,
            name="polyglot",
            children=[
                TaxonomyNode(
                    node_id="mod:polyglot",
                    tier=Tier.MODULE,
                    name="polyglot",
                    children=[
                        TaxonomyNode(
                            node_id="cont:billing",
                            tier=Tier.CONTAINER,
                            name="billing",
                            marker_file="Billing.csproj",
                        )
                    ],
                )
            ],
        ),
    )

    gen = ContentGenerator(index, tree, summaries=[])
    deps = gen.detect_manifest_dependencies()
    assert "org.springframework.boot:spring-boot-starter-web" in deps
    assert "com.acme.custom:custom-ledger-sdk" in deps
    assert "MediatR" in deps
    assert "Vendor.CustomTelemetry" in deps
    assert "io.ktor:ktor-server-core:2.3.0" in deps
    assert not any("${" in d for d in deps)

    tech = gen.generate_tech()
    assert "dependencies" in tech.facts
    assert "MediatR" in tech.facts["dependencies"]


def test_discover_real_repos_and_multi_workspace_list(monkeypatch):
    monkeypatch.setenv("REPOATLAS_LLM_API_KEY", "")
    monkeypatch.setenv("REPOATLAS_API_TOKEN", "")

    mock_gh_payload = {
        "items": [
            {
                "full_name": "spring-projects/spring-petclinic",
                "description": "A sample Spring Boot application",
                "language": "Java",
                "stargazers_count": 9683,
                "size": 11005,
                "topics": ["spring-boot", "java"],
            },
            {
                "full_name": "ardalis/CleanArchitecture",
                "description": "Clean Architecture Solution Template",
                "language": "C#",
                "stargazers_count": 18553,
                "size": 3998,
                "topics": ["dotnet", "clean-architecture"],
            },
        ]
    }

    with TestClient(app) as client:
        # Mock pooled async client for deterministic GitHub API test
        async def _mock_get(*_args, **_kwargs):
            return httpx.Response(
                200,
                json=mock_gh_payload,
                request=httpx.Request("GET", "https://api.github.com/search/repositories"),
            )

        monkeypatch.setattr(app.state.llm_http_client, "get", _mock_get)

        targets_res = client.get("/api/demo-targets")
        assert targets_res.status_code == 200
        targets = targets_res.json()["targets"]
        demo_entry = next(t for t in targets if t["target"] == "demo")
        assert demo_entry["kind"] == "seed"
        assert any(t["target"] == "sqshq/piggymetrics" and t["kind"] == "real-product" for t in targets)
        assert any(t["target"] == "aspnetrun/run-aspnetcore-microservices" and t["kind"] == "real-product" for t in targets)
        assert any(t["target"] == "elunez/eladmin" and t["kind"] == "real-product" for t in targets)
        assert any(t["target"] == "ardalis/CleanArchitecture" for t in targets)
        assert any(t["target"] == "spring-projects/spring-petclinic" for t in targets)

        disc_res = client.get("/api/repos/discover", params={"q": "clean architecture", "language": "all"})
        assert disc_res.status_code == 200
        disc_data = disc_res.json()
        assert disc_data["source"] == "github-live"
        assert len(disc_data["items"]) == 2
        assert disc_data["items"][0]["full_name"] == "spring-projects/spring-petclinic"

        # Fallback works gracefully when GitHub is unreachable
        async def _mock_fail(*_args, **_kwargs):
            raise httpx.ConnectError("offline")

        monkeypatch.setattr(app.state.llm_http_client, "get", _mock_fail)
        fb_res = client.get("/api/repos/discover", params={"q": "petclinic", "language": "java"})
        assert fb_res.status_code == 200
        assert fb_res.json()["source"] == "verified-catalog"
        assert any(item["full_name"] == "spring-projects/spring-petclinic" for item in fb_res.json()["items"])

        # Multi-repo workspace listing
        a1 = client.post("/api/analyze", json={"target": "demo", "use_llm": False})
        assert a1.status_code == 200
        listed = client.get("/api/analyses")
        assert listed.status_code == 200
        analyses = listed.json()["analyses"]
        assert len(analyses) >= 1
        assert analyses[0]["analysis_id"] == a1.json()["analysis_id"]


def test_canonical_repo_name():
    temp_clone = Path("C:/tmp/repoatlas_repo_abc123")
    local_dir = Path("D:/projects/billing-platform")

    assert _canonical_repo_name("sqshq/piggymetrics", temp_clone, is_remote=True) == "piggymetrics"
    assert (
        _canonical_repo_name(
            "https://github.com/aspnetrun/run-aspnetcore-microservices.git",
            temp_clone,
            is_remote=True,
        )
        == "run-aspnetcore-microservices"
    )
    assert _canonical_repo_name("git@github.com:foo/bar.git", temp_clone, is_remote=True) == "bar"
    assert _canonical_repo_name("D:/projects/billing-platform", local_dir, is_remote=False) == "billing-platform"
    assert _canonical_repo_name("///...", temp_clone, is_remote=True) == "repoatlas_repo_abc123"


def test_detect_api_endpoints_and_entrypoints(tmp_path: Path):
    symbols = [
        ASTSymbolNode(
            symbol_id="java:app",
            language=Language.JAVA,
            kind=SymbolKind.CLASS,
            name="AccountServiceApplication",
            fully_qualified_name="com.piggymetrics.account.AccountServiceApplication",
            file_path="account-service/src/main/java/com/piggymetrics/account/AccountServiceApplication.java",
            range=SourceRange(start_line=10, end_line=22),
            annotations=[AnnotationInfo(name="SpringBootApplication")],
        ),
        ASTSymbolNode(
            symbol_id="java:app_main",
            language=Language.JAVA,
            kind=SymbolKind.METHOD,
            name="main",
            fully_qualified_name="com.piggymetrics.account.AccountServiceApplication.main",
            file_path="account-service/src/main/java/com/piggymetrics/account/AccountServiceApplication.java",
            range=SourceRange(start_line=14, end_line=18),
            parent_symbol_id="java:app",
        ),
        ASTSymbolNode(
            symbol_id="java:ctrl",
            language=Language.JAVA,
            kind=SymbolKind.CLASS,
            name="AccountController",
            fully_qualified_name="com.piggymetrics.account.controller.AccountController",
            file_path="account-service/src/main/java/com/piggymetrics/account/controller/AccountController.java",
            range=SourceRange(start_line=18, end_line=60),
            annotations=[AnnotationInfo(name="RestController"), AnnotationInfo(name="RequestMapping")],
        ),
        ASTSymbolNode(
            symbol_id="java:get_account",
            language=Language.JAVA,
            kind=SymbolKind.METHOD,
            name="getAccountByName",
            fully_qualified_name="com.piggymetrics.account.controller.AccountController.getAccountByName",
            file_path="account-service/src/main/java/com/piggymetrics/account/controller/AccountController.java",
            range=SourceRange(start_line=32, end_line=38),
            annotations=[AnnotationInfo(name="GetMapping")],
            parent_symbol_id="java:ctrl",
        ),
        ASTSymbolNode(
            symbol_id="cs:program",
            language=Language.CSHARP,
            kind=SymbolKind.CLASS,
            name="Program",
            fully_qualified_name="Basket.API.Program",
            file_path="src/Services/Basket/Basket.API/Program.cs",
            range=SourceRange(start_line=1, end_line=35),
        ),
        ASTSymbolNode(
            symbol_id="cs:ctrl",
            language=Language.CSHARP,
            kind=SymbolKind.CLASS,
            name="BasketController",
            fully_qualified_name="Basket.API.Controllers.BasketController",
            file_path="src/Services/Basket/Basket.API/Controllers/BasketController.cs",
            range=SourceRange(start_line=12, end_line=55),
            annotations=[AnnotationInfo(name="ApiController"), AnnotationInfo(name="Route")],
        ),
        ASTSymbolNode(
            symbol_id="cs:post_basket",
            language=Language.CSHARP,
            kind=SymbolKind.METHOD,
            name="UpdateBasket",
            fully_qualified_name="Basket.API.Controllers.BasketController.UpdateBasket",
            file_path="src/Services/Basket/Basket.API/Controllers/BasketController.cs",
            range=SourceRange(start_line=30, end_line=40),
            annotations=[AnnotationInfo(name="HttpPost")],
            parent_symbol_id="cs:ctrl",
        ),
    ]

    index = RepositoryIndex(
        repository_name="polyglot-ms",
        repository_path=str(tmp_path),
        symbols=symbols,
    )
    tree = TaxonomyTree(
        repository_name="polyglot-ms",
        repository_path=str(tmp_path),
        provider="heuristic",
        root=TaxonomyNode(node_id="repo:polyglot-ms", tier=Tier.REPOSITORY, name="polyglot-ms"),
    )
    gen = ContentGenerator(index, tree, summaries=[])

    endpoints = gen.detect_api_endpoints()
    assert (
        "com.piggymetrics.account.controller.AccountController [RestController, RequestMapping] "
        "(account-service/src/main/java/com/piggymetrics/account/controller/AccountController.java:L18)"
    ) in endpoints
    assert (
        "com.piggymetrics.account.controller.AccountController.getAccountByName [GetMapping] "
        "(account-service/src/main/java/com/piggymetrics/account/controller/AccountController.java:L32)"
    ) in endpoints
    assert (
        "Basket.API.Controllers.BasketController [ApiController, Route] "
        "(src/Services/Basket/Basket.API/Controllers/BasketController.cs:L12)"
    ) in endpoints
    assert (
        "Basket.API.Controllers.BasketController.UpdateBasket [HttpPost] "
        "(src/Services/Basket/Basket.API/Controllers/BasketController.cs:L30)"
    ) in endpoints

    entrypoints = gen.detect_entrypoints()
    assert (
        "com.piggymetrics.account.AccountServiceApplication "
        "(account-service/src/main/java/com/piggymetrics/account/AccountServiceApplication.java:L10)"
    ) in entrypoints
    assert (
        "com.piggymetrics.account.AccountServiceApplication.main "
        "(account-service/src/main/java/com/piggymetrics/account/AccountServiceApplication.java:L14)"
    ) in entrypoints
    assert "Basket.API.Program (src/Services/Basket/Basket.API/Program.cs:L1)" in entrypoints

    arch_facts = gen.generate_architecture().facts
    assert arch_facts["api_endpoints"] == endpoints
    assert arch_facts["entrypoints"] == entrypoints


def test_extract_readme_summary_and_payload(tmp_path: Path):
    readme = tmp_path / "README.md"
    readme.write_text(
        "\n".join(
            [
                "[![Build](https://img.shields.io/badge/build-passing-green)](https://example.com)",
                "![Logo](assets/logo.png)",
                "# PiggyMetrics",
                "<p align=\"center\">Personal finance microservice platform.</p>",
                "Built with [Spring Boot](https://spring.io/projects/spring-boot) and RabbitMQ for event-driven accounting.",
            ]
        ),
        encoding="utf-8",
    )

    summary = extract_readme_summary(tmp_path, max_chars=360)
    assert summary is not None
    assert "PiggyMetrics" in summary
    assert "Spring Boot" in summary
    assert "img.shields.io" not in summary
    assert "<p" not in summary
    assert "](" not in summary

    truncated = extract_readme_summary(tmp_path, max_chars=45)
    assert truncated is not None
    assert len(truncated) <= 45
    assert truncated.endswith("...")

    # Empty / badge-only README yields None
    badge_dir = tmp_path / "badges_only"
    badge_dir.mkdir()
    (badge_dir / "README.md").write_text("![badge](https://example.com/b.svg)\n#   \n<br/>", encoding="utf-8")
    assert extract_readme_summary(badge_dir) is None

    # Symlink README must be skipped safely
    sym_dir = tmp_path / "symlink_dir"
    sym_dir.mkdir()
    outside = tmp_path / "secret.txt"
    outside.write_text("Top secret content outside repo", encoding="utf-8")
    symlink_target = sym_dir / "README.md"
    try:
        os.symlink(outside, symlink_target)
        assert extract_readme_summary(sym_dir) is None
    except (OSError, NotImplementedError):
        # Fallback when Windows privilege blocks os.symlink: verify is_symlink guard directly.
        symlink_target.write_text("Should not be read when flagged as symlink", encoding="utf-8")
        orig_is_symlink = Path.is_symlink

        def _fake_is_symlink(self: Path) -> bool:
            if self == symlink_target:
                return True
            return orig_is_symlink(self)

        import unittest.mock
        with unittest.mock.patch.object(Path, "is_symlink", _fake_is_symlink):
            assert extract_readme_summary(sym_dir) is None

    # Verify _build_payload attaches readme_summary when available
    from ai_analysis.models import AnalysisResult
    from knowledge_graph.models import KnowledgeGraph, RepositoryMetadata

    idx = RepositoryIndex(repository_name="piggymetrics", repository_path=str(tmp_path))
    tree = TaxonomyTree(
        repository_name="piggymetrics",
        repository_path=str(tmp_path),
        provider="heuristic",
        root=TaxonomyNode(node_id="repo:piggymetrics", tier=Tier.REPOSITORY, name="piggymetrics"),
    )
    analysis_res = AnalysisResult(
        repository_name="piggymetrics",
        repository_path=str(tmp_path),
        taxonomy=tree,
        summaries=[],
        content=[],
        llm_enabled=False,
    )
    payload = _build_payload(
        "id-1",
        "sqshq/piggymetrics",
        {
            "repo_index": idx,
            "analysis_result": analysis_res,
            "graph": KnowledgeGraph(
                repository=RepositoryMetadata(name="piggymetrics", path=str(tmp_path))
            ),
        },
    )
    assert payload["repository"]["readme_summary"] == summary


def test_summarizer_caps_llm_calls_on_large_trees(tmp_path: Path):
    from ai_analysis.llm.base import LLMClient, LLMResponse
    from ai_analysis.models import TaxonomyNode, TaxonomyTree, Tier
    from ai_analysis.summarizer import DEFAULT_LARGE_REPO_LLM_CAP, Summarizer

    class CountingLLM(LLMClient):
        name = "counting"
        enabled = True

        def __init__(self) -> None:
            self.calls = 0

        def generate(self, prompt: str, *, system=None, tools=None, max_tokens=None) -> LLMResponse:
            self.calls += 1
            return LLMResponse(text="Architectural summary.")

    symbols: List[ASTSymbolNode] = []
    components = []
    for i in range(25):
        class_nodes = []
        for j in range(2):
            sid = f"sym:{i}:{j}"
            symbols.append(
                ASTSymbolNode(
                    symbol_id=sid,
                    language=Language.JAVA,
                    kind=SymbolKind.CLASS,
                    name=f"Class{i}_{j}",
                    fully_qualified_name=f"com.acme.Component{i}.Class{i}_{j}",
                    file_path=f"src/com/acme/Component{i}/Class{i}_{j}.java",
                    range=SourceRange(start_line=1, end_line=20),
                )
            )
            class_nodes.append(
                TaxonomyNode(
                    node_id=f"cls:{i}:{j}",
                    tier=Tier.CLASS,
                    name=f"Class{i}_{j}",
                    symbol_id=sid,
                )
            )
        components.append(
            TaxonomyNode(
                node_id=f"comp:{i}",
                tier=Tier.COMPONENT,
                name=f"Component{i}",
                children=class_nodes,
            )
        )
    root = TaxonomyNode(
        node_id="repo:big",
        tier=Tier.REPOSITORY,
        name="big-repo",
        children=[
            TaxonomyNode(
                node_id="mod:core",
                tier=Tier.MODULE,
                name="Core",
                children=components,
            )
        ],
    )
    tree = TaxonomyTree(
        repository_name="big-repo",
        repository_path=str(tmp_path),
        provider="heuristic",
        root=root,
    )
    idx = RepositoryIndex(repository_name="big-repo", repository_path=str(tmp_path), symbols=symbols)
    llm = CountingLLM()
    nodes = Summarizer(idx, tree, llm).run()

    assert len(nodes) > 60
    assert llm.calls == DEFAULT_LARGE_REPO_LLM_CAP
    by_id = {n.node_id: n for n in nodes}
    assert by_id["repo:big"].generated_by == "llm"
    assert by_id["mod:core"].generated_by == "llm"
