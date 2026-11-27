"""Repository Scanner — Implements US-1.1 and US-1.2.

Features:
- Accepts local paths or Git URLs (clones remote repos if needed).
- Scans repository directory structure respecting .gitignore rules.
- Identifies supported source files (.java, .cs).
- Saves repository directory structure locally (indexes/structure.json).
- Routes files to appropriate language parsers.
"""

from __future__ import annotations

import ipaddress
import json
import logging
import os
import re
import shutil
import socket
import subprocess
import tempfile
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Union
from urllib.parse import urlparse

import pathspec

from core_indexing.models import DirectoryNode, FileIndex, Language
from core_indexing.parsers.base import BaseLanguageParser
from core_indexing.parsers.csharp_parser import CSharpParser
from core_indexing.parsers.java_parser import JavaParser

logger = logging.getLogger(__name__)

# Default directory & file patterns to ignore if not in .gitignore
DEFAULT_EXCLUDES = {
    ".git", ".svn", ".hg", ".idea", ".vscode", "__pycache__",
    "node_modules", "bin", "obj", "target", "build", ".gradle",
}

ALLOWED_GIT_HOSTS = frozenset({"github.com", "gitlab.com", "bitbucket.org"})
MAX_GIT_CLONE_TIMEOUT_SEC = 60
MAX_CLONED_FILES = 5000
MAX_CLONED_BYTES = 100 * 1024 * 1024
MAX_SOURCE_FILE_BYTES = 1_048_576
_SHORTHAND_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+(?:\.git)?\Z")
_SSH_GIT_RE = re.compile(
    r"^git@(github\.com|gitlab\.com|bitbucket\.org):[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+\.git\Z"
)


def _is_public_hostname(hostname: str) -> bool:
    """Reject literal private/loopback/link-local IPs and resolved internal addresses."""
    host = (hostname or "").strip().strip("[]").lower()
    if not host or host == "localhost" or host.endswith(".local") or host.endswith(".internal"):
        return False

    try:
        ip = ipaddress.ip_address(host)
        return ip.is_global and not (ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified)
    except ValueError:
        pass

    if host in ALLOWED_GIT_HOSTS:
        return True

    try:
        infos = socket.getaddrinfo(host, None, type=socket.SOCK_STREAM)
    except OSError:
        return False

    if not infos:
        return False
    for info in infos:
        addr = info[4][0]
        try:
            ip = ipaddress.ip_address(addr.split("%")[0])
        except ValueError:
            return False
        if not ip.is_global or ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_multicast or ip.is_reserved or ip.is_unspecified:
            return False
    return True


def _has_safe_repo_segments(path_str: str) -> bool:
    parts = [p for p in path_str.strip("/").split("/") if p]
    return bool(parts) and all(p not in {".", ".."} for p in parts)


class RepositoryScanner:
    """Scans local or remote repositories for Java and C# code structures."""

    def __init__(self, target: str, output_dir: Optional[str] = None):
        """
        Parameters
        ----------
        target:
            Local file path or Git repository URL.
        output_dir:
            Directory where saved structure and index files will be stored.
            Defaults to ``RepoAtlas/indexes`` or current working dir ``indexes``.
        """
        self.target = target
        self.output_dir = Path(output_dir) if output_dir else Path("indexes")
        self.is_remote = self._is_git_url(target)
        self.repo_path: Path = Path()
        self._temp_dir: Optional[str] = None

        # Registered parsers
        self.parsers: Dict[str, BaseLanguageParser] = {
            ".java": JavaParser(),
            ".cs": CSharpParser(),
        }

    @staticmethod
    def _is_git_url(target: str) -> bool:
        """Check if target string is a safe Git URL or remote repository shorthand."""
        target_str = (target or "").strip()
        if not target_str or any(ch.isspace() or ord(ch) < 32 for ch in target_str):
            return False

        # Local filesystem paths (relative or absolute) are never remote git URLs
        if target_str.startswith((".", "/", "\\")) or Path(target_str).is_absolute():
            return False

        if _SSH_GIT_RE.match(target_str):
            path_part = target_str.split(":", 1)[1]
            return _has_safe_repo_segments(path_part)

        if target_str.startswith(("http://", "https://")):
            parsed = urlparse(target_str)
            if parsed.scheme != "https":
                return False
            if parsed.username or parsed.password or not parsed.hostname:
                return False
            host = parsed.hostname.lower()
            if not _has_safe_repo_segments(parsed.path):
                return False
            if host in ALLOWED_GIT_HOSTS:
                return len([p for p in parsed.path.strip("/").split("/") if p]) >= 2
            return parsed.path.endswith(".git") and _is_public_hostname(host)

        # Check shorthand format like owner/repo or owner/repo.git if local path does not exist
        if _SHORTHAND_RE.match(target_str) and _has_safe_repo_segments(target_str):
            if not Path(target_str).exists():
                return True

        return False

    @staticmethod
    def is_safe_public_https_target(target: str) -> bool:
        """Strict hosted-API guard: allow only public HTTPS URLs or owner/repo shorthands."""
        target_str = (target or "").strip()
        if not target_str or target_str.startswith("git@"):
            return False
        if not RepositoryScanner._is_git_url(target_str):
            return False
        if target_str.startswith("https://"):
            parsed = urlparse(target_str)
            return bool(parsed.hostname) and _is_public_hostname(parsed.hostname)
        return True

    def prepare_repository(self) -> Path:
        """Prepare repository path: clone if Git URL, or validate local path."""
        if self.is_remote:
            url = self.target.strip()
            if not url.startswith(("https://", "git@")):
                url = f"https://github.com/{url}"
                if not url.endswith(".git"):
                    url += ".git"
            if not self._is_git_url(url):
                raise ValueError("Rejected unsafe or malformed repository URL.")
            self.target = url
            logger.info("Cloning remote repository: %s", self.target)
            print(f"  -> Dang clone git repository tu: {self.target}...")
            self._temp_dir = tempfile.mkdtemp(prefix="repoatlas_repo_")
            clone_env = {
                **os.environ,
                "GIT_TERMINAL_PROMPT": "0",
                "GIT_ALLOW_PROTOCOL": "https:ssh" if self.target.startswith("git@") else "https",
            }
            cmd = [
                "git",
                "-c", "http.followRedirects=false",
                "-c", "core.symlinks=false",
                "clone",
                "--depth", "1",
                "--",
                self.target,
                self._temp_dir,
            ]
            try:
                subprocess.run(
                    cmd,
                    check=True,
                    capture_output=True,
                    text=True,
                    timeout=MAX_GIT_CLONE_TIMEOUT_SEC,
                    env=clone_env,
                )
                self.repo_path = Path(self._temp_dir).resolve()
                self._enforce_repo_quota()
            except subprocess.TimeoutExpired as e:
                self.cleanup()
                raise ValueError("Repository clone timed out.") from e
            except subprocess.CalledProcessError as e:
                logger.warning("git clone failed for %s: %s", self.target, (e.stderr or "")[:400])
                self.cleanup()
                raise ValueError("Failed to clone the specified remote repository.") from e
        else:
            local_path = Path(self.target).resolve()
            if not local_path.exists() or not local_path.is_dir():
                raise ValueError(f"Invalid local repository path: '{self.target}'")
            self.repo_path = local_path

        return self.repo_path

    def _enforce_repo_quota(self) -> None:
        """Prevent cloned-repository disk/inode DoS before indexing."""
        file_count = 0
        total_bytes = 0
        for root, dirs, files in os.walk(self.repo_path, followlinks=False):
            dirs[:] = [d for d in dirs if d != ".git"]
            for fname in files:
                fpath = Path(root) / fname
                if fpath.is_symlink():
                    continue
                file_count += 1
                try:
                    total_bytes += fpath.stat().st_size
                except OSError:
                    continue
                if file_count > MAX_CLONED_FILES or total_bytes > MAX_CLONED_BYTES:
                    self.cleanup()
                    raise ValueError("Repository exceeds maximum allowed size or file count limits.")

    def load_gitignore(self) -> Optional[pathspec.PathSpec]:
        """Load .gitignore rules if present in the repository root."""
        gitignore_file = self.repo_path / ".gitignore"
        if gitignore_file.exists():
            try:
                patterns = gitignore_file.read_text(encoding="utf-8").splitlines()
                return pathspec.PathSpec.from_lines("gitwildmatch", patterns)
            except Exception as e:
                logger.warning(f"Could not parse .gitignore file: {e}")
        return None

    def scan_structure(self) -> DirectoryNode:
        """Build the directory tree node structure respecting ignore patterns."""
        spec = self.load_gitignore()

        def _build_tree(current_path: Path, rel_path: str = "") -> DirectoryNode:
            node_name = current_path.name or str(current_path)
            node = DirectoryNode(
                name=node_name,
                path=rel_path or ".",
                is_directory=current_path.is_dir(),
                children=[],
            )

            if not current_path.is_dir():
                ext = current_path.suffix.lower()
                if ext == ".java":
                    node.language = Language.JAVA
                elif ext == ".cs":
                    node.language = Language.CSHARP
                return node

            try:
                entries = sorted(list(current_path.iterdir()), key=lambda p: (not p.is_dir(), p.name.lower()))
            except PermissionError:
                return node

            for entry in entries:
                if entry.name in DEFAULT_EXCLUDES or entry.is_symlink():
                    continue

                try:
                    entry.resolve().relative_to(self.repo_path.resolve())
                except ValueError:
                    continue

                entry_rel = entry.relative_to(self.repo_path).as_posix()

                if spec and spec.match_file(entry_rel):
                    continue

                child_node = _build_tree(entry, entry_rel)
                node.children.append(child_node)

            return node

        return _build_tree(self.repo_path)

    def save_structure(self, tree: DirectoryNode) -> Path:
        """Save repository structure to structure.json (US-1.2)."""
        self.output_dir.mkdir(parents=True, exist_ok=True)
        structure_file = self.output_dir / "structure.json"
        
        # Convert DirectoryNode to dict
        data = tree.model_dump(exclude_none=True)
        structure_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
        logger.info(f"Repository structure saved to {structure_file}")
        return structure_file

    def scan_and_parse(self) -> Tuple[DirectoryNode, List[FileIndex]]:
        """Run complete repository scan and parse all supported source files."""
        self.prepare_repository()
        tree = self.scan_structure()
        self.save_structure(tree)

        file_indexes: List[FileIndex] = []
        spec = self.load_gitignore()

        repo_root = self.repo_path.resolve()
        for root, dirs, files in os.walk(self.repo_path, followlinks=False):
            dirs[:] = [
                d for d in dirs
                if d not in DEFAULT_EXCLUDES and not (Path(root) / d).is_symlink()
            ]
            
            for file in sorted(files):
                file_path = Path(root) / file
                if file_path.is_symlink():
                    continue
                try:
                    file_path.resolve().relative_to(repo_root)
                except ValueError:
                    continue
                ext = file_path.suffix.lower()

                if ext not in self.parsers:
                    continue

                rel_path = file_path.relative_to(self.repo_path).as_posix()
                if spec and spec.match_file(rel_path):
                    continue

                try:
                    if file_path.stat().st_size > MAX_SOURCE_FILE_BYTES:
                        logger.warning("Skipping oversized source file '%s'", rel_path)
                        continue
                    content = file_path.read_text(encoding="utf-8")
                    parser = self.parsers[ext]
                    file_idx = parser.parse(
                        file_path=str(file_path),
                        content=content,
                        repo_path=str(self.repo_path),
                    )
                    file_indexes.append(file_idx)
                except Exception as e:
                    logger.error(f"Error parsing file '{rel_path}': {e}")

        return tree, file_indexes

    def cleanup(self):
        """Remove temporary directory if cloned from remote."""
        if self._temp_dir and os.path.exists(self._temp_dir):
            shutil.rmtree(self._temp_dir, ignore_errors=True)
            self._temp_dir = None
