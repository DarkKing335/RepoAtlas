import argparse
import os
import re
import shutil
import sys
import webbrowser
from pathlib import Path
from typing import Any, Dict, Optional

from dotenv import load_dotenv

# --- Import thư viện từ Member 1 (Core Indexing) ---
from core_indexing.indexer import RepositoryIndexer
from core_indexing.ir_generator import IRGenerator
from core_indexing.scanner import RepositoryScanner

# --- Import thư viện từ Member 3 (AI Analysis) ---
from ai_analysis.__main__ import run as run_ai_analysis
from ai_analysis.__main__ import write_result as write_ai_result
from ai_analysis.content import extract_readme_summary
from ai_analysis.llm.ollama import DEFAULT_ENDPOINT, DEFAULT_MODEL

# --- Import thư viện từ Member 2 (Knowledge Graph) ---
from knowledge_graph.builder import build_from_paths, write_graph

# --- Import thư viện từ Member 4 (Wiki Generation) ---
from wiki_generation.renderer import (
    WIKI_OUTPUT_DIR,
    generate_ai_context,
    generate_search_index,
    render_html_page,
    render_index_page,
    render_symbol_pages,
)


class AIConfig:
    """Class cấu hình giả lập argparse.Namespace để truyền cho Member 3"""

    def __init__(
        self,
        use_llm: bool,
        index_dir: str = "indexes",
        output_dir: str = "analysis",
        model: str = DEFAULT_MODEL,
        endpoint: str = DEFAULT_ENDPOINT,
        no_tools: bool = True,
    ):
        self.index_dir = index_dir
        self.output_dir = output_dir
        self.model = model
        self.endpoint = endpoint
        self.no_llm = not use_llm
        self.taxonomy = "auto"
        self.budget = 2000
        self.no_tools = no_tools
        self.verbose = False


def _canonical_repo_name(target: str, repo_path: Path, *, is_remote: bool) -> str:
    """Derive a clean repository name from a remote slug/URL or local directory."""
    fallback = Path(repo_path).name
    if not is_remote:
        return fallback

    cleaned = (target or "").strip().split("?", 1)[0].split("#", 1)[0].rstrip("/")
    slug = cleaned.rsplit("/", 1)[-1].rsplit(":", 1)[-1]
    if slug.endswith(".git"):
        slug = slug[:-4]
    sanitized = re.sub(r"[^A-Za-z0-9_.-]+", "", slug).strip(".")
    if not sanitized:
        return fallback
    return sanitized


def run_analysis_to_workspace(
    target_path: str,
    use_llm: bool,
    work_dir: Optional[Path] = None,
    wiki_dir: Optional[Path] = None,
    model: str = DEFAULT_MODEL,
    endpoint: str = DEFAULT_ENDPOINT,
    no_tools: bool = True,
    keep_sources: bool = False,
) -> Dict[str, Any]:
    """Execute the full RepoAtlas pipeline (Epics 1 -> 3 -> 2 -> 4) in a workspace directory.

    Raises FileNotFoundError if a local target_path does not exist.
    """
    is_remote = RepositoryScanner._is_git_url(target_path)
    if not is_remote:
        target_dir = Path(target_path).resolve()
        if not target_dir.exists():
            raise FileNotFoundError(f"Khong tim thay duong dan '{target_dir}'")
        print(f"START: Bat dau phan tich du an tai: {target_dir}")
    else:
        print(f"START: Bat dau phan tich du an tu Git URL: {target_path}")

    base_dir = Path(work_dir).resolve() if work_dir is not None else Path.cwd()
    index_dir = base_dir / "indexes"
    analysis_dir = base_dir / "analysis"
    graph_dir = base_dir / "graphs"
    resolved_wiki_dir = Path(wiki_dir).resolve() if wiki_dir is not None else WIKI_OUTPUT_DIR

    print(f"AI MODE: {'ON' if use_llm else 'OFF'}")
    print("-" * 50)

    scanner = None
    try:
        # 1. EPIC 1: Core Indexing
        print("1. [Epic 1] Dang quet ma nguon va tao AST...")
        scanner = RepositoryScanner(target=target_path, output_dir=str(index_dir))
        tree, file_indexes = scanner.scan_and_parse()

        if keep_sources:
            sources_root = (base_dir / "sources").resolve()
            sources_root.mkdir(parents=True, exist_ok=True)
            repo_root = Path(scanner.repo_path).resolve()
            for file_idx in file_indexes:
                src_file = (repo_root / file_idx.file_path).resolve()
                dst_file = (sources_root / file_idx.file_path).resolve()
                try:
                    src_file.relative_to(repo_root)
                    dst_file.relative_to(sources_root)
                except ValueError:
                    continue
                if src_file.is_file():
                    dst_file.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copy2(src_file, dst_file)

        repo_name = _canonical_repo_name(target_path, scanner.repo_path, is_remote=scanner.is_remote)
        readme_summary = extract_readme_summary(scanner.repo_path)

        indexer = RepositoryIndexer(
            repository_name=repo_name,
            repository_path=str(scanner.repo_path),
            directory_tree=tree,
            file_indexes=file_indexes,
        )
        repo_index = indexer.build_index()

        generator = IRGenerator(index=repo_index, output_dir=str(index_dir))
        generator.generate_all()

        # 2. EPIC 3: AI Analysis (Chạy trước Epic 2 vì Graph cần summaries.json)
        print("2. [Epic 3] Dang phan tich kien truc va tao tom tat...")
        ai_args = AIConfig(
            use_llm=use_llm,
            index_dir=str(index_dir),
            output_dir=str(analysis_dir),
            model=model,
            endpoint=endpoint,
            no_tools=no_tools,
        )
        analysis_result = run_ai_analysis(ai_args)
        write_ai_result(analysis_result, str(analysis_dir))

        # 3. EPIC 2: Knowledge Graph
        print("3. [Epic 2] Dang xay dung Knowledge Graph...")
        graph = build_from_paths(str(index_dir), str(analysis_dir))
        write_graph(graph, str(graph_dir))

        # 4. EPIC 4: Wiki Generation
        print("4. [Epic 4] Dang tao tai lieu Wiki HTML tinh...")
        for section in analysis_result.content:
            page_name = f"{section.key}.html"
            render_html_page(page_name, section.model_dump(), output_dir=resolved_wiki_dir)
            print(f"  -> Da tao {page_name}")

        print("  -> Dang sinh cac trang chi tiet symbols...")
        repo_index_dict = repo_index.model_dump(mode="json")
        analysis_dict = analysis_result.model_dump(mode="json", exclude_none=True)
        render_symbol_pages(repo_index_dict, output_dir=resolved_wiki_dir)

        print("  -> Dang sinh Search Index (JavaScript)...")
        generate_search_index(repo_index_dict, output_dir=resolved_wiki_dir)

        print("  -> Dang sinh AI Context (cho widget Ask Local AI)...")
        generate_ai_context(repo_index_dict, analysis_dict, output_dir=resolved_wiki_dir)

        print("  -> Dang tao trang Dashboard index.html...")
        render_index_page(repo_index_dict, analysis_dict, output_dir=resolved_wiki_dir)
        print("  -> Da tao index.html")

        print("-" * 50)
        print("SUCCESS: Phan tich hoan tat! Mo thu muc /wiki de xem tai lieu.")

        return {
            "repo_index": repo_index,
            "analysis_result": analysis_result,
            "graph": graph,
            "work_dir": base_dir,
            "wiki_dir": resolved_wiki_dir,
            "readme_summary": readme_summary,
        }
    finally:
        if scanner:
            scanner.cleanup()


def run_analysis_pipeline(
    target_path: str,
    use_llm: bool,
    open_browser: bool = True,
):
    try:
        result = run_analysis_to_workspace(
            target_path=target_path,
            use_llm=use_llm,
            work_dir=None,
            wiki_dir=WIKI_OUTPUT_DIR,
        )
    except FileNotFoundError as exc:
        print(f"ERROR: {exc}")
        sys.exit(1)

    if open_browser:
        wiki_index_path = result["wiki_dir"] / "index.html"
        try:
            if os.name == "nt":
                os.startfile(wiki_index_path)
            else:
                webbrowser.open(wiki_index_path.as_uri())
        except Exception:
            print(f"WARNING: Khong the tu dong bat trinh duyet. Ban hay click dup vao file nay nhe: {wiki_index_path}")


def main(argv=None):
    load_dotenv(Path(__file__).resolve().parent.parent / ".env", override=False)
    if hasattr(sys.stdout, "reconfigure") and sys.stdout.encoding != "utf-8":
        try:
            sys.stdout.reconfigure(encoding="utf-8")
        except Exception:
            pass
    parser = argparse.ArgumentParser(
        prog="repoatlas",
        description="RepoAtlas - Trình phân tích mã nguồn và tự động tạo tài liệu Wiki.",
    )

    subparsers = parser.add_subparsers(dest="command", required=True, help="Các lệnh khả dụng")

    analyze_parser = subparsers.add_parser("analyze", help="Phân tích dự án và tạo wiki")
    analyze_parser.add_argument(
        "path",
        type=str,
        nargs="?",
        default=".",
        help="Đường dẫn thư mục dự án (Mặc định: thư mục hiện tại)",
    )
    analyze_parser.add_argument(
        "--no-llm",
        action="store_true",
        help="Tắt LLM, chỉ tạo tài liệu dựa trên phân tích cấu trúc thô (nhanh hơn)",
    )
    analyze_parser.add_argument(
        "--no-open",
        action="store_true",
        help="Không tự động mở trình duyệt sau khi phân tích",
    )

    args = parser.parse_args(argv)

    if args.command == "analyze":
        use_llm = not args.no_llm
        run_analysis_pipeline(args.path, use_llm, open_browser=not args.no_open)


if __name__ == "__main__":
    main()
