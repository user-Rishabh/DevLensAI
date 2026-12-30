import os
import sys

# Ensure backend root is in sys.path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from dotenv import load_dotenv
load_dotenv()

from app.ingestion.filter import build_file_tree
from app.analysis.treesitter_parser import extract_file_edges_treesitter
from app.analysis.reverse_bfs import compute_dependents_bfs
from app.db import save_edges, get_edges, get_file_dependents, LOCAL_WORKSPACE_REPO_ID

def test_phase2():
    workspace_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    print(f"Testing Phase 2 on workspace: {workspace_root}")

    # 1. Build file tree
    file_tree = build_file_tree(workspace_root)
    assert file_tree is not None, "File tree build failed"

    # 2. Extract Tree-sitter edges
    edges = extract_file_edges_treesitter(workspace_root, file_tree, LOCAL_WORKSPACE_REPO_ID)
    print(f"\n[Tree-sitter AST] Successfully extracted {len(edges)} file-to-file import edges.")

    # Print sample edges
    print("\n--- Sample Tree-sitter Edges ---")
    for e in edges[:10]:
        print(f"  {e['source_file']} ---> {e['target_file']}")

    # 3. Save to database / cache
    save_edges(LOCAL_WORKSPACE_REPO_ID, edges)

    # 4. Verify retrieval from DB/cache
    cached_edges = get_edges(LOCAL_WORKSPACE_REPO_ID)
    assert len(cached_edges) == len(edges), "Cached edges count mismatch"

    # 5. Test reverse BFS for multiple files
    test_files = [
        "backend/app/db.py",
        "backend/app/analysis/dependency_graph.py",
        "frontend/src/lib/apiClient.ts"
    ]

    for tf in test_files:
        bfs_result = get_file_dependents(LOCAL_WORKSPACE_REPO_ID, tf, max_depth=3)
        print(f"\n=== Reverse BFS Dependents for '{tf}' (Depth <= {bfs_result['max_depth']}) ===")
        print(f"Total dependents: {bfs_result['total_dependents']}")
        print(f"Breakdown by depth: {bfs_result['depth_breakdown']}")

        for dep in bfs_result["dependents"][:8]:
            path_str = " -> ".join(dep["path"])
            print(f"  [Depth {dep['depth']} - {dep['relation']}] {dep['file']}")
            print(f"     evidence: {dep['evidence']} | path: {path_str}")

    print("\n[SUCCESS] Phase 2 Tree-sitter & Reverse BFS test passed successfully!")

if __name__ == "__main__":
    test_phase2()
