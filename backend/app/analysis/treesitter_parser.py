import os
import json
from typing import List, Set, Optional, Dict, Any

try:
    import tree_sitter
    import tree_sitter_python
    import tree_sitter_javascript
    import tree_sitter_typescript
    HAS_TREE_SITTER = True
except ImportError:
    HAS_TREE_SITTER = False

# Lazy-loaded Tree-sitter language parsers
_PARSERS: Dict[str, Any] = {}

def get_parser(language: str):
    """Lazily loads and returns the Tree-sitter Parser for a given language."""
    if not HAS_TREE_SITTER:
        return None
    if language in _PARSERS:
        return _PARSERS[language]

    try:
        if language == "python":
            lang = tree_sitter.Language(tree_sitter_python.language())
            parser = tree_sitter.Parser(lang)
            _PARSERS["python"] = parser
            return parser
        elif language == "javascript":
            lang = tree_sitter.Language(tree_sitter_javascript.language())
            parser = tree_sitter.Parser(lang)
            _PARSERS["javascript"] = parser
            return parser
        elif language == "typescript":
            lang = tree_sitter.Language(tree_sitter_typescript.language_typescript())
            parser = tree_sitter.Parser(lang)
            _PARSERS["typescript"] = parser
            return parser
        elif language == "tsx":
            lang = tree_sitter.Language(tree_sitter_typescript.language_tsx())
            parser = tree_sitter.Parser(lang)
            _PARSERS["tsx"] = parser
            return parser
    except Exception as e:
        print(f"[DevLens AI Warning] Failed to initialize Tree-sitter parser for {language}: {str(e)}")

    return None


# ---------------------------------------------------------------------------
# Path resolution helpers
# ---------------------------------------------------------------------------

def resolve_js_ts_target(import_str: str, current_file: str, project_files: Set[str]) -> Optional[str]:
    """
    Resolves relative JS/TS/TSX imports to a concrete file in project_files.
    Ignores non-relative package imports (e.g. 'react', '@xyflow/react').
    """
    if not (import_str.startswith("./") or import_str.startswith("../") or import_str.startswith("/")):
        return None

    current_dir = os.path.dirname(current_file).replace("\\", "/")
    # Normalize path
    target_raw = os.path.normpath(os.path.join(current_dir, import_str)).replace("\\", "/")

    # If it directly matches (e.g. with extension provided)
    if target_raw in project_files:
        return target_raw

    # Extensions to probe
    extensions = [".tsx", ".ts", ".jsx", ".js", ".json", ".css"]
    for ext in extensions:
        candidate = f"{target_raw}{ext}"
        if candidate in project_files:
            return candidate

    # Index files (directory imports e.g. ./components -> ./components/index.tsx)
    for ext in extensions:
        candidate = f"{target_raw}/index{ext}"
        if candidate in project_files:
            return candidate

    return None


def resolve_py_target(import_module: str, dots: int, current_file: str, project_files: Set[str]) -> List[str]:
    """
    Resolves Python imports (absolute or relative) to concrete files in project_files.
    Handles relative imports (dots), module files (mod.py), and package inits (mod/__init__.py).
    """
    resolved: List[str] = []
    current_dir = os.path.dirname(current_file).replace("\\", "/")

    if dots > 0:
        # Relative import
        dir_parts = current_dir.split("/") if current_dir else []
        # 1 dot = current directory; 2 dots = parent directory, etc.
        for _ in range(dots - 1):
            if dir_parts:
                dir_parts.pop()
        base_dir = "/".join(dir_parts)
        
        module_rel_path = import_module.replace(".", "/") if import_module else ""
        candidate_base = f"{base_dir}/{module_rel_path}".strip("/").rstrip("/")
        
        candidates = [
            f"{candidate_base}.py",
            f"{candidate_base}/__init__.py"
        ]
        for cand in candidates:
            cand_norm = cand.lstrip("/")
            if cand_norm in project_files:
                resolved.append(cand_norm)

    else:
        # Absolute/package import e.g. "app.db" or "backend.app.api.routes"
        module_path = import_module.replace(".", "/")
        candidates = [
            f"{module_path}.py",
            f"{module_path}/__init__.py"
        ]
        
        # 1. Direct match
        for cand in candidates:
            if cand in project_files:
                resolved.append(cand)

        # 2. Match with current file's top-level directory prefix (e.g. "backend/app/db.py")
        file_parts = current_file.replace("\\", "/").split("/")
        if len(file_parts) > 1:
            top_prefix = file_parts[0]
            for cand in candidates:
                prefixed = f"{top_prefix}/{cand}"
                if prefixed in project_files and prefixed not in resolved:
                    resolved.append(prefixed)

        # 3. Suffix match against all project files
        for cand in candidates:
            suffix = f"/{cand}"
            for pf in project_files:
                norm_pf = pf.replace("\\", "/")
                if norm_pf.endswith(suffix) and norm_pf not in resolved:
                    resolved.append(norm_pf)

    return resolved


# ---------------------------------------------------------------------------
# Tree-sitter Import Extractors
# ---------------------------------------------------------------------------

def extract_js_ts_imports_treesitter(code_bytes: bytes, current_file: str, project_files: Set[str], language: str = "typescript") -> List[str]:
    """
    Extracts imported project files from JS/TS/TSX code using Tree-sitter AST traversal.
    Covers import statements, export from statements, require() calls, and dynamic import() calls.
    """
    parser = get_parser(language)
    if not parser:
        return []

    try:
        tree = parser.parse(code_bytes)
    except Exception:
        return []

    imported_targets: Set[str] = set()

    def clean_str_node(node) -> str:
        raw = node.text.decode("utf-8", errors="ignore").strip()
        # Strip surrounding quotes
        if (raw.startswith("'") and raw.endswith("'")) or (raw.startswith('"') and raw.endswith('"')):
            return raw[1:-1]
        return raw

    def walk(node):
        # 1. import statement: import ... from './target' or import './target'
        if node.type == "import_statement":
            for child in node.children:
                if child.type == "string":
                    import_str = clean_str_node(child)
                    target = resolve_js_ts_target(import_str, current_file, project_files)
                    if target and target != current_file:
                        imported_targets.add(target)

        # 2. export statement: export { ... } from './target' or export * from './target'
        elif node.type == "export_statement":
            for child in node.children:
                if child.type == "string":
                    import_str = clean_str_node(child)
                    target = resolve_js_ts_target(import_str, current_file, project_files)
                    if target and target != current_file:
                        imported_targets.add(target)

        # 3. call_expression: require('./target') or import('./target')
        elif node.type == "call_expression":
            fn_node = node.child_by_field_name("function")
            if fn_node and fn_node.text in (b"require", b"import"):
                args_node = node.child_by_field_name("arguments")
                if args_node:
                    for arg in args_node.children:
                        if arg.type == "string":
                            import_str = clean_str_node(arg)
                            target = resolve_js_ts_target(import_str, current_file, project_files)
                            if target and target != current_file:
                                imported_targets.add(target)

        for c in node.children:
            walk(c)

    walk(tree.root_node)
    return list(imported_targets)


def extract_python_imports_treesitter(code_bytes: bytes, current_file: str, project_files: Set[str]) -> List[str]:
    """
    Extracts imported project files from Python code using Tree-sitter AST traversal.
    Accurately resolves:
    1. 'import app.db' -> resolves app.db to project file
    2. 'from app.db import supabase' -> resolves app.db to project file
    3. 'from app import db' -> resolves app.db (submodule) to project file
    4. 'from ..analysis import git_hotspots' -> resolves relative import to project file
    5. 'from . import cleanup' -> resolves relative submodule to project file
    """
    parser = get_parser("python")
    if not parser:
        return []

    try:
        tree = parser.parse(code_bytes)
    except Exception:
        return []

    imported_targets: Set[str] = set()

    for node in tree.root_node.children:
        # Case 1: import os, app.db
        if node.type == "import_statement":
            for child in node.children:
                if child.type == "dotted_name":
                    mod_name = child.text.decode("utf-8", errors="ignore").strip()
                    for tgt in resolve_py_target(mod_name, 0, current_file, project_files):
                        if tgt != current_file:
                            imported_targets.add(tgt)
                elif child.type == "aliased_import":
                    name_child = child.child_by_field_name("name")
                    if name_child:
                        mod_name = name_child.text.decode("utf-8", errors="ignore").strip()
                        for tgt in resolve_py_target(mod_name, 0, current_file, project_files):
                            if tgt != current_file:
                                imported_targets.add(tgt)

        # Case 2: from app.db import supabase OR from app import db OR from . import cleanup
        elif node.type == "import_from_statement":
            module_node = node.child_by_field_name("module_name")
            mod_name = ""
            dots = 0

            if module_node:
                raw_mod = module_node.text.decode("utf-8", errors="ignore").strip()
                if module_node.type == "relative_import":
                    for ch in raw_mod:
                        if ch == ".":
                            dots += 1
                        else:
                            break
                    mod_name = raw_mod[dots:]
                else:
                    mod_name = raw_mod

            # 1. Try resolving base module if present (e.g. "from app.db import supabase" -> "app.db")
            if mod_name or dots > 0:
                for tgt in resolve_py_target(mod_name, dots, current_file, project_files):
                    if tgt != current_file:
                        imported_targets.add(tgt)

            # 2. Also check if any imported symbol is a submodule/file (e.g. "from app import db" or "from . import cleanup")
            past_import = False
            for child in node.children:
                if child.type == "import":
                    past_import = True
                    continue
                if past_import:
                    sym_name = None
                    if child.type in ("dotted_name", "identifier"):
                        sym_name = child.text.decode("utf-8", errors="ignore").strip()
                    elif child.type == "aliased_import":
                        orig = child.child_by_field_name("name")
                        if orig:
                            sym_name = orig.text.decode("utf-8", errors="ignore").strip()

                    if sym_name:
                        combined_mod = f"{mod_name}.{sym_name}".strip(".") if mod_name else sym_name
                        for tgt in resolve_py_target(combined_mod, dots, current_file, project_files):
                            if tgt != current_file:
                                imported_targets.add(tgt)

    return list(imported_targets)


def extract_ipynb_imports_treesitter(content: str, current_file: str, project_files: Set[str]) -> List[str]:
    """Extracts Python import targets from code cells within Jupyter Notebooks using Tree-sitter."""
    try:
        nb_data = json.loads(content)
        code_chunks = []
        for cell in nb_data.get("cells", []):
            if cell.get("cell_type") == "code":
                src = cell.get("source", [])
                if isinstance(src, list):
                    code_chunks.extend(src)
                elif isinstance(src, str):
                    code_chunks.append(src)
        if code_chunks:
            full_code = "".join(code_chunks).encode("utf-8")
            return extract_python_imports_treesitter(full_code, current_file, project_files)
    except Exception:
        pass
    return []


# ---------------------------------------------------------------------------
# Public Graph Builder: extract_file_edges
# ---------------------------------------------------------------------------

def extract_file_edges_treesitter(local_path: str, file_tree: dict, repo_id: str) -> List[Dict[str, Any]]:
    """
    Extracts all file-to-file import edges across the codebase using Tree-sitter AST.
    Returns structured edges for storage in the `edges` table:
    [
        {"repo_id": repo_id, "source_file": "backend/app/main.py", "target_file": "backend/app/api/routes.py", "edge_type": "import"}
    ]
    """
    from app.analysis.dependency_graph import get_all_project_files
    project_files = get_all_project_files(file_tree)

    edges: List[Dict[str, Any]] = []
    seen: Set[tuple] = set()

    for file_rel in project_files:
        full_path = os.path.join(local_path, file_rel)
        if not os.path.isfile(full_path):
            continue

        _, ext = os.path.splitext(file_rel)
        ext = ext.lower()

        try:
            with open(full_path, "rb") as f:
                code_bytes = f.read()
        except OSError:
            continue

        targets: List[str] = []

        if ext == ".py":
            targets = extract_python_imports_treesitter(code_bytes, file_rel, project_files)
        elif ext in (".ts", ".js"):
            lang = "typescript" if ext == ".ts" else "javascript"
            targets = extract_js_ts_imports_treesitter(code_bytes, file_rel, project_files, language=lang)
        elif ext in (".tsx", ".jsx"):
            lang = "tsx" if ext == ".tsx" else "javascript"
            targets = extract_js_ts_imports_treesitter(code_bytes, file_rel, project_files, language=lang)
        elif ext == ".ipynb":
            targets = extract_ipynb_imports_treesitter(code_bytes.decode("utf-8", errors="ignore"), file_rel, project_files)

        for target in targets:
            if target != file_rel:
                pair = (repo_id, file_rel, target)
                if pair not in seen:
                    seen.add(pair)
                    edges.append({
                        "repo_id": repo_id,
                        "source_file": file_rel,
                        "target_file": target,
                        "edge_type": "import"
                    })

    return edges
