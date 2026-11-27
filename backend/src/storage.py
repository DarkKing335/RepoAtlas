"""PostgreSQL persistence store for RepoAtlas analyses, source snapshots, and AI caches.

Gracefully degrades to a disabled no-op when ``DATABASE_URL`` is unset, keeping
local development and offline unit tests zero-dependency while giving Render and
cloud deployments durable storage across restarts and free-tier sleep cycles.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

logger = logging.getLogger(__name__)

MAX_PERSISTED_ANALYSES = int(os.getenv("REPOATLAS_MAX_PERSISTED_ANALYSES", "30"))
MAX_PERSISTED_SOURCE_BYTES = int(os.getenv("REPOATLAS_MAX_PERSISTED_SOURCE_BYTES", "8000000"))

try:
    import psycopg  # type: ignore[import-not-found]
    from psycopg.types.json import Jsonb  # type: ignore[import-not-found]
except ImportError:  # pragma: no cover - handled cleanly if driver missing
    psycopg = None  # type: ignore[assignment]
    Jsonb = None  # type: ignore[assignment]


def _normalize_database_url(raw_url: str) -> str:
    val = (raw_url or "").strip()
    if not val:
        return ""
    if val.startswith("postgres://"):
        val = "postgresql://" + val[len("postgres://") :]
    if not val.startswith("postgresql://"):
        raise ValueError("DATABASE_URL must start with postgresql:// or postgres://")
    return val


def collect_sources_snapshot(
    sources_dir: Path,
    *,
    max_total_bytes: int = MAX_PERSISTED_SOURCE_BYTES,
) -> Dict[str, str]:
    """Read source files under *sources_dir* into a bounded relative-path map."""
    if not sources_dir.is_dir():
        return {}

    root = sources_dir.resolve()
    snapshot: Dict[str, str] = {}
    total_bytes = 0

    for current_root, dirs, files in os.walk(root, followlinks=False):
        dirs[:] = sorted(d for d in dirs if not (Path(current_root) / d).is_symlink())
        for fname in sorted(files):
            fpath = Path(current_root) / fname
            if fpath.is_symlink():
                continue
            try:
                resolved = fpath.resolve()
                resolved.relative_to(root)
                size = resolved.stat().st_size
            except (OSError, ValueError):
                continue

            if size > 1_048_576 or total_bytes + size > max_total_bytes:
                continue

            try:
                text = resolved.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue

            rel_path = resolved.relative_to(root).as_posix()
            snapshot[rel_path] = text
            total_bytes += size

    return snapshot


def restore_sources_snapshot(sources_dir: Path, sources_map: Dict[str, Any]) -> None:
    """Safely materialize a persisted *sources_map* back under *sources_dir*."""
    if not isinstance(sources_map, dict) or not sources_map:
        return

    sources_dir.mkdir(parents=True, exist_ok=True)
    root = sources_dir.resolve()

    for rel_key, content in sources_map.items():
        if not isinstance(rel_key, str) or not isinstance(content, str):
            continue
        rel_clean = rel_key.replace("\\", "/").lstrip("/")
        if not rel_clean or rel_clean.startswith("..") or "/../" in rel_clean:
            continue
        target = (root / rel_clean).resolve()
        try:
            target.relative_to(root)
        except ValueError:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")


def _wrap_jsonb(value: Any) -> Any:
    if Jsonb is not None:
        return Jsonb(value)
    return json.dumps(value, ensure_ascii=False)


def _decode_json_col(value: Any, default: Any) -> Any:
    if value is None:
        return default
    if isinstance(value, (dict, list)):
        return value
    if isinstance(value, (bytes, bytearray)):
        value = value.decode("utf-8", errors="replace")
    if isinstance(value, str):
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return default
    return default


class PostgresStore:
    """Thread-safe PostgreSQL persistence store with graceful fallback."""

    def __init__(
        self,
        database_url: Optional[str] = None,
        *,
        max_persisted_analyses: int = MAX_PERSISTED_ANALYSES,
        connect_fn: Optional[Callable[[str], Any]] = None,
    ) -> None:
        raw_url = os.getenv("DATABASE_URL", "") if database_url is None else database_url
        self._dsn = ""
        self._init_error = False
        try:
            self._dsn = _normalize_database_url(raw_url)
        except ValueError:
            logger.warning("Ignoring invalid DATABASE_URL scheme; PostgreSQL persistence disabled.")
            self._init_error = True

        self.max_persisted_analyses = max(1, int(max_persisted_analyses))
        self._connect_fn = connect_fn
        self._lock = threading.RLock()
        self._conn: Any = None
        self._healthy = False

    @property
    def enabled(self) -> bool:
        if not self._dsn or self._init_error:
            return False
        return self._connect_fn is not None or psycopg is not None

    @property
    def healthy(self) -> bool:
        return self.enabled and self._healthy

    def _get_conn(self) -> Any:
        if not self.enabled:
            return None
        if self._conn is not None and not getattr(self._conn, "closed", False):
            return self._conn
        if self._connect_fn is not None:
            self._conn = self._connect_fn(self._dsn)
        else:
            self._conn = psycopg.connect(self._dsn, autocommit=True, connect_timeout=5)
        return self._conn

    def _reset_conn(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except Exception:
                pass
            self._conn = None

    def ensure_schema(self) -> bool:
        if not self.enabled:
            self._healthy = False
            return False

        with self._lock:
            try:
                conn = self._get_conn()
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        CREATE TABLE IF NOT EXISTS repoatlas_analyses (
                            analysis_id TEXT PRIMARY KEY,
                            target TEXT NOT NULL,
                            repo_name TEXT NOT NULL,
                            languages JSONB NOT NULL DEFAULT '[]'::jsonb,
                            total_files INTEGER NOT NULL DEFAULT 0,
                            total_symbols INTEGER NOT NULL DEFAULT 0,
                            total_relationships INTEGER NOT NULL DEFAULT 0,
                            llm_enabled BOOLEAN NOT NULL DEFAULT FALSE,
                            model TEXT,
                            edge_count INTEGER NOT NULL DEFAULT 0,
                            payload_json JSONB NOT NULL,
                            sources_json JSONB NOT NULL DEFAULT '{}'::jsonb,
                            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
                            updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                        )
                        """
                    )
                    cur.execute(
                        """
                        CREATE INDEX IF NOT EXISTS idx_repoatlas_analyses_updated
                        ON repoatlas_analyses (updated_at DESC)
                        """
                    )
                    cur.execute(
                        """
                        CREATE TABLE IF NOT EXISTS repoatlas_ai_cache (
                            cache_key TEXT PRIMARY KEY,
                            analysis_id TEXT NOT NULL
                                REFERENCES repoatlas_analyses(analysis_id) ON DELETE CASCADE,
                            namespace TEXT NOT NULL,
                            query_text TEXT NOT NULL,
                            response_json JSONB NOT NULL,
                            created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
                        )
                        """
                    )
                    cur.execute(
                        """
                        CREATE INDEX IF NOT EXISTS idx_repoatlas_ai_cache_analysis
                        ON repoatlas_ai_cache (analysis_id, namespace)
                        """
                    )
                self._healthy = True
                return True
            except Exception as exc:
                logger.warning("PostgreSQL schema initialization unavailable (%s).", type(exc).__name__)
                self._reset_conn()
                self._healthy = False
                return False

    def save_analysis(
        self,
        analysis_id: str,
        target: str,
        payload: Dict[str, Any],
        sources_map: Optional[Dict[str, str]] = None,
    ) -> bool:
        if not self.enabled:
            return False

        repo = payload.get("repository", {})
        graph_stats = payload.get("graph", {}).get("stats", {})

        with self._lock:
            try:
                conn = self._get_conn()
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO repoatlas_analyses (
                            analysis_id, target, repo_name, languages,
                            total_files, total_symbols, total_relationships,
                            llm_enabled, model, edge_count,
                            payload_json, sources_json, created_at, updated_at
                        )
                        VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, NOW(), NOW())
                        ON CONFLICT (analysis_id) DO UPDATE SET
                            target = EXCLUDED.target,
                            repo_name = EXCLUDED.repo_name,
                            languages = EXCLUDED.languages,
                            total_files = EXCLUDED.total_files,
                            total_symbols = EXCLUDED.total_symbols,
                            total_relationships = EXCLUDED.total_relationships,
                            llm_enabled = EXCLUDED.llm_enabled,
                            model = EXCLUDED.model,
                            edge_count = EXCLUDED.edge_count,
                            payload_json = EXCLUDED.payload_json,
                            sources_json = EXCLUDED.sources_json,
                            updated_at = NOW()
                        """,
                        (
                            analysis_id,
                            target,
                            str(repo.get("name") or target),
                            _wrap_jsonb(repo.get("languages") or []),
                            int(repo.get("total_files") or 0),
                            int(repo.get("total_symbols") or 0),
                            int(repo.get("total_relationships") or 0),
                            bool(repo.get("llm_enabled", False)),
                            repo.get("model"),
                            int(graph_stats.get("edge_count") or 0),
                            _wrap_jsonb(payload),
                            _wrap_jsonb(sources_map or {}),
                        ),
                    )
                    cur.execute(
                        """
                        DELETE FROM repoatlas_analyses
                        WHERE analysis_id NOT IN (
                            SELECT analysis_id
                            FROM repoatlas_analyses
                            ORDER BY updated_at DESC
                            LIMIT %s
                        )
                        """,
                        (self.max_persisted_analyses,),
                    )
                self._healthy = True
                return True
            except Exception as exc:
                logger.warning("Failed to persist analysis '%s' to PostgreSQL (%s).", analysis_id, type(exc).__name__)
                self._reset_conn()
                self._healthy = False
                return False

    def list_analyses(self, limit: Optional[int] = None) -> List[Dict[str, Any]]:
        if not self.enabled:
            return []

        cap = max(1, int(limit or self.max_persisted_analyses))
        with self._lock:
            try:
                conn = self._get_conn()
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT
                            analysis_id, target, repo_name, languages,
                            total_files, total_symbols, total_relationships,
                            llm_enabled, model, edge_count
                        FROM repoatlas_analyses
                        ORDER BY updated_at DESC
                        LIMIT %s
                        """,
                        (cap,),
                    )
                    rows = cur.fetchall()
                self._healthy = True
                items: List[Dict[str, Any]] = []
                for row in rows:
                    (
                        analysis_id,
                        target,
                        repo_name,
                        languages,
                        total_files,
                        total_symbols,
                        total_relationships,
                        llm_enabled,
                        model,
                        edge_count,
                    ) = row
                    items.append(
                        {
                            "analysis_id": analysis_id,
                            "target": target,
                            "repository": {
                                "name": repo_name,
                                "languages": _decode_json_col(languages, []),
                                "total_files": int(total_files or 0),
                                "total_symbols": int(total_symbols or 0),
                                "total_relationships": int(total_relationships or 0),
                                "llm_enabled": bool(llm_enabled),
                                "model": model,
                            },
                            "graph_stats": {"edge_count": int(edge_count or 0)},
                        }
                    )
                return items
            except Exception as exc:
                logger.warning("Failed to list analyses from PostgreSQL (%s).", type(exc).__name__)
                self._reset_conn()
                self._healthy = False
                return []

    def load_analysis(self, analysis_id: str) -> Optional[Dict[str, Any]]:
        if not self.enabled:
            return None

        with self._lock:
            try:
                conn = self._get_conn()
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT target, payload_json, sources_json
                        FROM repoatlas_analyses
                        WHERE analysis_id = %s
                        """,
                        (analysis_id,),
                    )
                    row = cur.fetchone()
                    if row is None:
                        self._healthy = True
                        return None
                    cur.execute(
                        "UPDATE repoatlas_analyses SET updated_at = NOW() WHERE analysis_id = %s",
                        (analysis_id,),
                    )
                self._healthy = True
                target, payload_col, sources_col = row
                payload = _decode_json_col(payload_col, None)
                sources = _decode_json_col(sources_col, {})
                if not isinstance(payload, dict):
                    return None
                return {
                    "target": target,
                    "payload": payload,
                    "sources": sources if isinstance(sources, dict) else {},
                }
            except Exception as exc:
                logger.warning("Failed to load analysis '%s' from PostgreSQL (%s).", analysis_id, type(exc).__name__)
                self._reset_conn()
                self._healthy = False
                return None

    def save_ai_cache(
        self,
        cache_key: str,
        analysis_id: str,
        namespace: str,
        query_text: str,
        response_payload: Dict[str, Any],
    ) -> bool:
        if not self.enabled:
            return False

        with self._lock:
            try:
                conn = self._get_conn()
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        INSERT INTO repoatlas_ai_cache (
                            cache_key, analysis_id, namespace, query_text, response_json, created_at
                        )
                        VALUES (%s, %s, %s, %s, %s, NOW())
                        ON CONFLICT (cache_key) DO UPDATE SET
                            response_json = EXCLUDED.response_json,
                            created_at = NOW()
                        """,
                        (
                            cache_key,
                            analysis_id,
                            namespace,
                            query_text[:1000],
                            _wrap_jsonb(response_payload),
                        ),
                    )
                self._healthy = True
                return True
            except Exception as exc:
                logger.warning("Failed to persist AI cache entry to PostgreSQL (%s).", type(exc).__name__)
                self._reset_conn()
                self._healthy = False
                return False

    def get_ai_cache(self, cache_key: str) -> Optional[Dict[str, Any]]:
        if not self.enabled:
            return None

        with self._lock:
            try:
                conn = self._get_conn()
                with conn.cursor() as cur:
                    cur.execute(
                        """
                        SELECT response_json
                        FROM repoatlas_ai_cache
                        WHERE cache_key = %s
                        """,
                        (cache_key,),
                    )
                    row = cur.fetchone()
                self._healthy = True
                if row is None:
                    return None
                decoded = _decode_json_col(row[0], None)
                return dict(decoded) if isinstance(decoded, dict) else None
            except Exception as exc:
                logger.warning("Failed to read AI cache entry from PostgreSQL (%s).", type(exc).__name__)
                self._reset_conn()
                self._healthy = False
                return None

    def close(self) -> None:
        with self._lock:
            self._reset_conn()
            self._healthy = False
