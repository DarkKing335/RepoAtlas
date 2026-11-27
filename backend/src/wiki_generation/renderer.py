import json
import re
from pathlib import Path
from typing import Optional, Union

from jinja2 import Environment, FileSystemLoader, select_autoescape

# 1. Khai báo mỏ neo đường dẫn tuyệt đối (mặc định cho CLI / backward compatibility)
BACKEND_DIR = Path(__file__).resolve().parent.parent.parent
WIKI_OUTPUT_DIR = BACKEND_DIR / "wiki"


def _resolve_output_dir(output_dir: Optional[Union[str, Path]] = None) -> Path:
    """Resolve and ensure the target wiki output directory exists."""
    target = Path(output_dir) if output_dir is not None else WIKI_OUTPUT_DIR
    target.mkdir(parents=True, exist_ok=True)
    (target / "symbols").mkdir(parents=True, exist_ok=True)
    return target


def _safe_symbol_filename(fqn: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9_.-]", "_", fqn or "symbol").replace("..", "_").lstrip(".")
    return f"{cleaned or 'symbol'}.html"


def get_template_env():
    current_dir = Path(__file__).resolve().parent
    template_dir = current_dir / "templates"
    return Environment(
        loader=FileSystemLoader(str(template_dir)),
        autoescape=select_autoescape(["html", "htm", "xml"]),
    )


def render_html_page(
    template_name: str,
    section_data: dict,
    output_dir: Optional[Union[str, Path]] = None,
):
    """
    Hàm render tổng quát.
    Nhận tên file template (ví dụ: 'tech.html') và dữ liệu section (từ Member 3).
    """
    out_dir = _resolve_output_dir(output_dir)
    env = get_template_env()
    template = env.get_template(template_name)
    html_output = template.render(section=section_data, rel_prefix="")

    output_path = out_dir / template_name
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(html_output)


def render_symbol_pages(
    repository_index: dict,
    output_dir: Optional[Union[str, Path]] = None,
):
    """
    Hàm render symbols nhận thẳng dữ liệu index từ tham số.
    """
    symbols = repository_index.get("symbols", [])
    if not symbols:
        return

    out_dir = _resolve_output_dir(output_dir)
    env = get_template_env()
    template = env.get_template("symbol.html")

    count = 0
    for symbol in symbols:
        fqn = symbol.get("fully_qualified_name")
        if not fqn:
            continue

        safe_filename = _safe_symbol_filename(fqn)
        html_output = template.render(symbol=symbol, rel_prefix="../")

        symbols_root = (out_dir / "symbols").resolve()
        output_path = (symbols_root / safe_filename).resolve()
        output_path.relative_to(symbols_root)
        with open(output_path, "w", encoding="utf-8") as out_f:
            out_f.write(html_output)
        count += 1


def render_index_page(
    repository_index: dict,
    analysis_data: dict = None,
    output_dir: Optional[Union[str, Path]] = None,
):
    """
    Renders the master landing page wiki/index.html.
    """
    out_dir = _resolve_output_dir(output_dir)
    env = get_template_env()
    template = env.get_template("index.html")

    repo_data = {
        "name": repository_index.get("repository_name", "Project"),
        "languages": repository_index.get("languages", []),
        "files": repository_index.get("files", []),
        "symbols": repository_index.get("symbols", []),
        "relationships": repository_index.get("relationships", []),
    }

    html_output = template.render(repository=repo_data, analysis=analysis_data or {}, rel_prefix="")
    output_path = out_dir / "index.html"
    with open(output_path, "w", encoding="utf-8") as f:
        f.write(html_output)


def generate_search_index(
    repository_index,
    output_dir: Optional[Union[str, Path]] = None,
):
    """Tạo file JSON chứa index tìm kiếm cho toàn bộ website (pages, files, symbols)."""
    out_dir = _resolve_output_dir(output_dir)
    search_data = [
        {"name": "Project Overview", "kind": "page", "url": "index.html"},
        {"name": "Technology Stack", "kind": "page", "url": "tech.html"},
        {"name": "Architecture", "kind": "page", "url": "architecture.html"},
        {"name": "Modules", "kind": "page", "url": "modules.html"},
        {"name": "Tests", "kind": "page", "url": "tests.html"},
    ]

    file_primary_url = {}
    for symbol in repository_index.get("symbols", []):
        fqn = symbol.get("fully_qualified_name")
        if fqn:
            safe_filename = _safe_symbol_filename(fqn)
            url = f"symbols/{safe_filename}"
            file_path = symbol.get("file_path")
            if file_path and file_path not in file_primary_url:
                file_primary_url[file_path] = url
            search_data.append({"name": fqn, "kind": symbol.get("kind", "symbol"), "url": url})

    for file_entry in repository_index.get("files", []):
        file_path = file_entry.get("file_path")
        if file_path:
            search_data.append({
                "name": file_path,
                "kind": "file",
                "url": file_primary_url.get(file_path, "modules.html"),
            })

    index_path = out_dir / "search_index.json"

    with open(index_path, "w", encoding="utf-8") as f:
        json.dump(search_data, f, ensure_ascii=False)
    print("✅ Đã tạo Search Index (search_index.json)")


def _format_signature(symbol: dict) -> str:
    """Renders a human-readable signature string for a symbol."""
    signature = symbol.get("signature") or {}
    params = signature.get("parameters") or []
    param_str = ", ".join(
        f"{p.get('type', '?')} {p.get('name', '?')}" for p in params
    )
    return_type = signature.get("return_type")
    if return_type:
        return f"{return_type} {symbol.get('name')}({param_str})"
    return f"{symbol.get('name')}({param_str})"


def generate_ai_context(
    repository_index,
    analysis_data=None,
    output_dir: Optional[Union[str, Path]] = None,
):
    """Tạo file JSON giàu ngữ cảnh cho widget 'Ask Local AI'.

    Bổ sung thông tin chi tiết về từng symbol (docstring, file path, signature,
    annotations) cùng các section nội dung wiki (tech, tests, architecture,
    modules) để AI có thể trả lời câu hỏi về repo được phân tích.
    """
    out_dir = _resolve_output_dir(output_dir)
    symbols = []
    for symbol in repository_index.get("symbols", []):
        fqn = symbol.get("fully_qualified_name")
        if not fqn:
            continue
        safe_filename = _safe_symbol_filename(fqn)
        entry = {
            "name": symbol.get("name"),
            "fully_qualified_name": fqn,
            "kind": symbol.get("kind"),
            "language": symbol.get("language"),
            "file_path": symbol.get("file_path"),
            "docstring": symbol.get("docstring"),
            "signature": _format_signature(symbol) if symbol.get("signature") else None,
            "annotations": [a.get("name") for a in symbol.get("annotations", [])],
            "modifiers": symbol.get("modifiers", []),
            "parent_symbol_id": symbol.get("parent_symbol_id"),
            "url": f"symbols/{safe_filename}",
        }
        symbols.append(entry)

    sections = []
    if analysis_data:
        for section in analysis_data.get("content", []):
            sections.append({
                "key": section.get("key"),
                "title": section.get("title"),
                "body": section.get("body"),
                "facts": section.get("facts", {}),
            })

    summaries = []
    if analysis_data:
        for summary in analysis_data.get("summaries", []):
            summaries.append({
                "node_id": summary.get("node_id"),
                "name": summary.get("name"),
                "tier": summary.get("tier"),
                "summary": summary.get("summary"),
            })

    context = {
        "repository_name": repository_index.get("repository_name", "Project"),
        "repository_path": repository_index.get("repository_path"),
        "languages": repository_index.get("languages", []),
        "symbols": symbols,
        "sections": sections,
        "summaries": summaries,
    }

    context_path = out_dir / "wiki_context.json"
    with open(context_path, "w", encoding="utf-8") as f:
        json.dump(context, f, ensure_ascii=False)
    print("✅ Đã tạo AI Context (wiki_context.json)")
