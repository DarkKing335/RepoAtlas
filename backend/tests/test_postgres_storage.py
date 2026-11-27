"""Unit & API integration tests for PostgreSQL persistence (storage.py + api.py)."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import pytest
from fastapi.testclient import TestClient

BACKEND_ROOT = Path(__file__).resolve().parent.parent
SRC_ROOT = BACKEND_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

import api as api_module  # noqa: E402
from storage import (  # noqa: E402
    PostgresStore,
    _normalize_database_url,
    collect_sources_snapshot,
    restore_sources_snapshot,
)


class _FakeMemoryCursor:
    def __init__(self, state: Dict[str, Any]) -> None:
        self.state = state
        self._rows: List[Tuple[Any, ...]] = []

    def __enter__(self) -> "_FakeMemoryCursor":
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        return None

    def execute(self, sql: str, params: Tuple[Any, ...] = ()) -> None:
        normalized = " ".join(sql.split())
        self.state["queries"].append(normalized)
        if normalized.startswith("CREATE TABLE") or normalized.startswith("CREATE INDEX"):
            self._rows = []
            return
        if normalized.startswith("INSERT INTO repoatlas_analyses"):
            (
                aid,
                target,
                repo_name,
                languages,
                total_files,
                total_symbols,
                total_rels,
                llm_enabled,
                model,
                edge_count,
                payload_json,
                sources_json,
            ) = params
            self.state["seq"] += 1
            self.state["analyses"][aid] = {
                "analysis_id": aid,
                "target": target,
                "repo_name": repo_name,
                "languages": getattr(languages, "obj", languages),
                "total_files": total_files,
                "total_symbols": total_symbols,
                "total_relationships": total_rels,
                "llm_enabled": llm_enabled,
                "model": model,
                "edge_count": edge_count,
                "payload_json": getattr(payload_json, "obj", payload_json),
                "sources_json": getattr(sources_json, "obj", sources_json),
                "updated_seq": self.state["seq"],
            }
            return
        if normalized.startswith("DELETE FROM repoatlas_analyses"):
            limit = int(params[0])
            ordered = sorted(
                self.state["analyses"].values(),
                key=lambda r: r["updated_seq"],
                reverse=True,
            )
            keep_ids = {r["analysis_id"] for r in ordered[:limit]}
            for k in [k for k in self.state["analyses"] if k not in keep_ids]:
                self.state["analyses"].pop(k, None)
            return
        if "FROM repoatlas_analyses ORDER BY updated_at DESC LIMIT" in normalized:
            limit = int(params[0])
            ordered = sorted(
                self.state["analyses"].values(),
                key=lambda r: r["updated_seq"],
                reverse=True,
            )[:limit]
            self._rows = [
                (
                    r["analysis_id"],
                    r["target"],
                    r["repo_name"],
                    r["languages"],
                    r["total_files"],
                    r["total_symbols"],
                    r["total_relationships"],
                    r["llm_enabled"],
                    r["model"],
                    r["edge_count"],
                )
                for r in ordered
            ]
            return
        if "SELECT target, payload_json, sources_json FROM repoatlas_analyses WHERE analysis_id = %s" in normalized:
            row = self.state["analyses"].get(params[0])
            self._rows = (
                [(row["target"], row["payload_json"], row["sources_json"])] if row else []
            )
            return
        if normalized.startswith("UPDATE repoatlas_analyses SET updated_at"):
            aid = params[0]
            if aid in self.state["analyses"]:
                self.state["seq"] += 1
                self.state["analyses"][aid]["updated_seq"] = self.state["seq"]
            return
        if normalized.startswith("INSERT INTO repoatlas_ai_cache"):
            cache_key, aid, ns, query_text, resp_json = params
            self.state["ai_cache"][cache_key] = getattr(resp_json, "obj", resp_json)
            return
        if "SELECT response_json FROM repoatlas_ai_cache WHERE cache_key = %s" in normalized:
            val = self.state["ai_cache"].get(params[0])
            self._rows = [(val,)] if val is not None else []
            return

    def fetchall(self) -> List[Tuple[Any, ...]]:
        return list(self._rows)

    def fetchone(self) -> Optional[Tuple[Any, ...]]:
        return self._rows[0] if self._rows else None


class _FakeMemoryConnection:
    def __init__(self, state: Dict[str, Any]) -> None:
        self.state = state
        self.closed = False

    def cursor(self) -> _FakeMemoryCursor:
        return _FakeMemoryCursor(self.state)

    def close(self) -> None:
        self.closed = True


def _make_fake_store(max_persisted: int = 10) -> Tuple[PostgresStore, Dict[str, Any]]:
    state: Dict[str, Any] = {"analyses": {}, "ai_cache": {}, "queries": [], "seq": 0}
    store = PostgresStore(
        "postgres://user:pass@localhost:5432/repoatlas",
        max_persisted_analyses=max_persisted,
        connect_fn=lambda _dsn: _FakeMemoryConnection(state),
    )
    return store, state


def test_normalize_database_url_and_disabled_store():
    assert _normalize_database_url("") == ""
    assert _normalize_database_url("postgres://u:p@host:5432/db") == "postgresql://u:p@host:5432/db"
    assert _normalize_database_url("postgresql://u:p@host/db?sslmode=require") == "postgresql://u:p@host/db?sslmode=require"
    with pytest.raises(ValueError):
        _normalize_database_url("mysql://u:p@host/db")

    disabled = PostgresStore("")
    assert disabled.enabled is False
    assert disabled.healthy is False
    assert disabled.ensure_schema() is False
    assert disabled.list_analyses() == []


def test_source_snapshot_collect_and_restore_security(tmp_path: Path):
    src = tmp_path / "src"
    (src / "com" / "acme").mkdir(parents=True)
    (src / "com" / "acme" / "App.java").write_text("class App {}", encoding="utf-8")

    snapshot = collect_sources_snapshot(src)
    assert snapshot == {"com/acme/App.java": "class App {}"}

    # Inject malicious path traversal keys and ensure restore rejects them safely
    out = tmp_path / "restored"
    snapshot_with_attack = {
        **snapshot,
        "../outside.txt": "pwned",
        "com/../../escape.txt": "pwned",
        "/abs.txt": "should-stay-confined",
    }
    restore_sources_snapshot(out, snapshot_with_attack)
    assert (out / "com" / "acme" / "App.java").read_text(encoding="utf-8") == "class App {}"
    assert not (tmp_path / "outside.txt").exists()
    assert not (tmp_path / "escape.txt").exists()


def test_postgres_store_crud_pruning_and_error_resilience():
    store, state = _make_fake_store(max_persisted=2)
    assert store.enabled is True
    assert store.ensure_schema() is True
    assert store.healthy is True

    for i in range(3):
        payload = {
            "repository": {
                "name": f"repo-{i}",
                "languages": ["java"],
                "total_files": i + 1,
                "total_symbols": (i + 1) * 5,
                "total_relationships": i,
                "llm_enabled": False,
                "model": None,
            },
            "graph": {"stats": {"edge_count": i * 2}},
        }
        assert store.save_analysis(f"aid-{i}", f"owner/repo-{i}", payload, {"Main.java": "class Main {}"}) is True

    # Max persisted cap = 2 keeps the 2 most recent
    listed = store.list_analyses()
    assert [x["analysis_id"] for x in listed] == ["aid-2", "aid-1"]

    loaded = store.load_analysis("aid-1")
    assert loaded is not None
    assert loaded["target"] == "owner/repo-1"
    assert loaded["sources"] == {"Main.java": "class Main {}"}

    # AI cache persistence
    assert store.save_ai_cache("k1", "aid-1", "system_design", "full", {"summary": "cached"}) is True
    assert store.get_ai_cache("k1") == {"summary": "cached"}

    # Connection error degrades gracefully without crashing
    def _failing_connect(_dsn: str):
        raise RuntimeError("db unavailable")

    broken = PostgresStore("postgresql://u:p@localhost:5432/db", connect_fn=_failing_connect)
    assert broken.ensure_schema() is False
    assert broken.healthy is False
    assert broken.list_analyses() == []
    assert broken.load_analysis("aid-1") is None


def test_api_restores_analysis_wiki_and_source_from_postgres(monkeypatch: pytest.MonkeyPatch):
    store, _state = _make_fake_store(max_persisted=5)
    store.ensure_schema()
    monkeypatch.setattr(api_module, "_DB_STORE", store)

    with TestClient(api_module.app) as client:
        h = client.get("/api/health").json()
        assert h["database_configured"] is True
        assert h["database_connected"] is True

        res = client.post("/api/analyze", json={"target": "demo", "use_llm": False})
        assert res.status_code == 200
        aid = res.json()["analysis_id"]

        sd = client.post("/api/system-design", json={"analysis_id": aid, "use_llm": False, "focus": "full"})
        assert sd.status_code == 200

        # Simulate container restart / cold sleep: wipe all in-memory caches
        with api_module._CACHE_RLOCK:
            for entry in list(api_module._ANALYSIS_CACHE.values()):
                entry.cleanup()
            api_module._ANALYSIS_CACHE.clear()
        api_module._RESPONSE_CACHE.invalidate_analysis(aid)

        # Workspace list still shows persisted analysis
        ws = client.get("/api/analyses").json()["analyses"]
        assert any(item["analysis_id"] == aid for item in ws)

        # Loading analysis, source snippet, static wiki, and cached system design works seamlessly
        restored = client.get(f"/api/analyses/{aid}")
        assert restored.status_code == 200
        assert restored.json()["repository"]["name"] == "sample_repo"

        first_file = restored.json()["files"][0]["file_path"]
        src_resp = client.get(f"/api/analyses/{aid}/source", params={"file_path": first_file})
        assert src_resp.status_code == 200
        assert src_resp.json()["total_lines"] > 0

        wiki_resp = client.get(f"/api/wiki/{aid}/index.html")
        assert wiki_resp.status_code == 200
        assert "sample_repo" in wiki_resp.text

        sd_cached = client.post("/api/system-design", json={"analysis_id": aid, "use_llm": False, "focus": "full"})
        assert sd_cached.status_code == 200
        assert sd_cached.json()["cached"] is True
