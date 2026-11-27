"""Tests for the RepoAtlas FastAPI HTTP service."""

from fastapi.testclient import TestClient

from api import app


def test_health_and_demo_targets():
    with TestClient(app) as client:
        health = client.get("/api/health")
        assert health.status_code == 200
        data = health.json()
        assert data["status"] == "ok"
        assert data["demo_available"] is True

        targets = client.get("/api/demo-targets")
        assert targets.status_code == 200
        assert len(targets.json()["targets"]) >= 1


def test_analyze_rejects_local_paths():
    with TestClient(app) as client:
        resp = client.post("/api/analyze", json={"target": "/etc/passwd", "use_llm": False})
        assert resp.status_code == 400


def test_analyze_demo_end_to_end_and_queries(monkeypatch):
    monkeypatch.setenv("REPOATLAS_LLM_API_KEY", "")
    monkeypatch.setenv("REPOATLAS_LLM_PROVIDER", "")
    with TestClient(app) as client:
        resp = client.post("/api/analyze", json={"target": "demo", "use_llm": False})
        assert resp.status_code == 200
        payload = resp.json()

        analysis_id = payload["analysis_id"]
        assert payload["repository"]["total_files"] > 0
        assert payload["repository"]["total_symbols"] > 0
        assert "architecture" in payload["sections"]
        assert payload["graph"]["stats"]["node_count"] > 0
        assert payload["graph"]["stats"]["edge_count"] > 0

        # Cached fetch
        cached = client.get(f"/api/analyses/{analysis_id}")
        assert cached.status_code == 200
        assert cached.json()["analysis_id"] == analysis_id

        # Search files & symbols
        search_res = client.get(f"/api/analyses/{analysis_id}/search", params={"q": "Payment"})
        assert search_res.status_code == 200
        search_items = search_res.json()["results"]
        assert any(item["type"] in ("file", "symbol") for item in search_items)

        # Graph query on a real node
        first_node_id = payload["graph"]["nodes"][0]["id"]
        graph_res = client.get(
            f"/api/analyses/{analysis_id}/graph/query",
            params={"node_id": first_node_id, "direction": "both"},
        )
        assert graph_res.status_code == 200
        assert graph_res.json()["node"]["id"] == first_node_id

        # Wiki serving
        wiki_res = client.get(payload["wiki_url"])
        assert wiki_res.status_code == 200
        assert "RepoAtlas" in wiki_res.text

        # Path traversal blocked
        bad_wiki = client.get(f"/api/wiki/{analysis_id}/../../pyproject.toml")
        assert bad_wiki.status_code in (403, 404)

        # Source file slice on a real symbol
        sym = next(s for s in payload["symbols"] if s.get("file_path") and s.get("range"))
        s_range = sym["range"]
        source_res = client.get(
            f"/api/analyses/{analysis_id}/source",
            params={
                "file_path": sym["file_path"],
                "start_line": s_range["start_line"],
                "end_line": s_range["end_line"],
            },
        )
        assert source_res.status_code == 200
        source_data = source_res.json()
        assert source_data["file_path"] == sym["file_path"]
        assert source_data["total_lines"] >= s_range["end_line"]
        assert source_data["start_line"] == s_range["start_line"]
        assert source_data["end_line"] == s_range["end_line"]
        assert len(source_data["lines"]) == (s_range["end_line"] - s_range["start_line"] + 1)
        assert source_data["lines"][0]["line"] == s_range["start_line"]
        assert source_data["lines"][-1]["line"] == s_range["end_line"]

        # Source path traversal blocked & missing file 404
        bad_source = client.get(
            f"/api/analyses/{analysis_id}/source",
            params={"file_path": "../../pyproject.toml"},
        )
        assert bad_source.status_code in (403, 404)

        missing_source = client.get(
            f"/api/analyses/{analysis_id}/source",
            params={"file_path": "nonexistent/MissingFile.java"},
        )
        assert missing_source.status_code == 404

        # Chat endpoint
        chat_res = client.post(
            "/api/chat",
            json={"analysis_id": analysis_id, "question": "What modules and architecture are in this repo?"},
        )
        assert chat_res.status_code == 200
        assert chat_res.json()["mode"] == "grounded-retrieval"
        assert len(chat_res.json()["answer"]) > 20
