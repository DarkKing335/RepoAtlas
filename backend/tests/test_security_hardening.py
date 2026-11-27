"""Security regression tests covering OWASP Top 10, SSRF, XSS, symlinks, and API hardening."""

from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from ai_analysis.llm.openai_compatible import OpenAICompatibleClient, OpenAICompatibleError
from api import MAX_SOURCE_LINES, app
from core_indexing.scanner import RepositoryScanner
from wiki_generation.renderer import _safe_symbol_filename, render_symbol_pages


def test_ssrf_and_git_url_validation_rejects_dangerous_targets(monkeypatch):
    monkeypatch.setenv("REPOATLAS_LLM_API_KEY", "")
    dangerous_targets = [
        "http://github.com/org/repo.git",
        "https://github.com@169.254.169.254/latest/meta-data.git",
        "https://127.0.0.1/repo.git",
        "https://169.254.169.254/repo.git",
        "https://10.0.0.5/repo.git",
        "https://localhost/repo.git",
        "git@github.com:org/repo.git",
        "git@internal.local:org/repo.git",
        "owner/..",
        "https://github.com/org/repo\n--upload-pack=evil",
        "file:///etc/passwd",
        "ext::sh -c id",
    ]

    with TestClient(app) as client:
        for target in dangerous_targets:
            res = client.post("/api/analyze", json={"target": target, "use_llm": False})
            assert res.status_code == 400, f"Expected 400 for dangerous target {target!r}, got {res.status_code}"

    # CLI scanner still supports allowlisted SSH format while blocking non-allowlisted SSH & HTTP
    assert RepositoryScanner._is_git_url("git@github.com:example/repo.git")
    assert not RepositoryScanner._is_git_url("git@127.0.0.1:example/repo.git")
    assert not RepositoryScanner._is_git_url("http://github.com/example/repo.git")


def test_scanner_skips_symlinks(tmp_path: Path):
    repo = tmp_path / "repo"
    repo.mkdir()
    secret = tmp_path / "secret.txt"
    secret.write_text("public class LeakedSecret {}", encoding="utf-8")

    (repo / "Safe.java").write_text("public class Safe {}", encoding="utf-8")
    symlink_path = repo / "Evil.java"
    try:
        os.symlink(secret, symlink_path)
    except OSError:
        pytest.skip("Symlink creation requires elevated privileges on this Windows host")

    scanner = RepositoryScanner(str(repo), output_dir=str(tmp_path / "out"))
    _tree, file_indexes = scanner.scan_and_parse()
    parsed_names = [Path(fi.file_path).name for fi in file_indexes]
    assert "Safe.java" in parsed_names
    assert "Evil.java" not in parsed_names


def test_wiki_xss_autoescape_and_safe_filename(tmp_path: Path):
    safe = _safe_symbol_filename("com.acme/../../<script>alert(1)</script>")
    assert "/" not in safe and "\\" not in safe and ".." not in safe and "<" not in safe

    repo_index = {
        "repository_name": "xss_test",
        "languages": ["java"],
        "symbols": [
            {
                "symbol_id": "sym1",
                "name": "Exploit<script>alert(1)</script>",
                "fully_qualified_name": "com.acme.Exploit",
                "kind": "class",
                "language": "java",
                "file_path": "src/Exploit.java",
                "docstring": "<script>alert('xss')</script>",
                "range": {"start_line": 1, "end_line": 10},
                "modifiers": ["public"],
                "annotations": [],
                "signature": {"parameters": [], "return_type": None},
            }
        ],
    }
    render_symbol_pages(repo_index, output_dir=tmp_path)
    html_file = tmp_path / "symbols" / "com.acme.Exploit.html"
    assert html_file.exists()
    rendered = html_file.read_text(encoding="utf-8")
    assert "<script>alert(1)</script>" not in rendered
    assert "<script>alert('xss')</script>" not in rendered
    assert "&lt;script&gt;" in rendered


def test_security_headers_wiki_csp_auth_and_source_cap(monkeypatch):
    monkeypatch.setenv("REPOATLAS_LLM_API_KEY", "")
    monkeypatch.setenv("REPOATLAS_API_TOKEN", "")

    with TestClient(app) as client:
        res = client.post("/api/analyze", json={"target": "demo", "use_llm": False})
        assert res.status_code == 200
        data = res.json()
        analysis_id = data["analysis_id"]
        assert len(analysis_id) >= 20  # High-entropy token

        # Global security headers + wiki CSP
        wiki_res = client.get(data["wiki_url"])
        assert wiki_res.status_code == 200
        assert wiki_res.headers.get("x-content-type-options") == "nosniff"
        assert wiki_res.headers.get("x-frame-options") == "DENY"
        assert "default-src 'self'" in (wiki_res.headers.get("content-security-policy") or "")

        # Source slice enforces MAX_SOURCE_LINES even when large end_line is passed
        sym = next(s for s in data["symbols"] if s.get("file_path"))
        src_res = client.get(
            f"/api/analyses/{analysis_id}/source",
            params={"file_path": sym["file_path"], "start_line": 1, "end_line": 9999999},
        )
        assert src_res.status_code == 200
        assert len(src_res.json()["lines"]) <= MAX_SOURCE_LINES

        # Optional API token gate enforces 401 when REPOATLAS_API_TOKEN is set
        monkeypatch.setenv("REPOATLAS_API_TOKEN", "super-secret-prod-token")
        unauth = client.post("/api/analyze", json={"target": "demo", "use_llm": False})
        assert unauth.status_code == 401
        bad_auth = client.post(
            "/api/analyze",
            json={"target": "demo", "use_llm": False},
            headers={"Authorization": "Bearer wrong-token"},
        )
        assert bad_auth.status_code == 401
        good_auth = client.post(
            "/api/analyze",
            json={"target": "demo", "use_llm": False},
            headers={"Authorization": "Bearer super-secret-prod-token"},
        )
        assert good_auth.status_code == 200


def test_openai_client_rejects_insecure_http_remote_url():
    with pytest.raises(OpenAICompatibleError):
        OpenAICompatibleClient(api_key="k", base_url="http://api.external.example.com/v1")

    # Localhost http:// remains permitted for local mocks/dev servers
    local_client = OpenAICompatibleClient(api_key="k", base_url="http://127.0.0.1:11434/v1")
    local_client.close()


def test_rate_limiter_enforces_429():
    from api import _SlidingWindowRateLimiter

    limiter = _SlidingWindowRateLimiter(limit=2, window_seconds=60.0)
    limiter.check("1.2.3.4")
    limiter.check("1.2.3.4")
    with pytest.raises(Exception) as exc_info:
        limiter.check("1.2.3.4")
    assert getattr(exc_info.value, "status_code", None) == 429
