from collections import deque
from typing import List, Dict, Any, Set, Tuple

def compute_dependents_bfs(
    edges: List[Dict[str, Any]],
    target_file: str,
    max_depth: int = 3
) -> Dict[str, Any]:
    """
    Performs reverse Breadth-First Search (BFS) on file import edges to find all files
    that depend on target_file up to max_depth (default: 3).

    Edge convention:
      source_file -> target_file (source_file imports target_file).
      A dependent of target_file is a file that imports target_file (an incoming edge).
    """
    normalized_target = target_file.replace("\\", "/").strip().lstrip("./").lower()

    # Build reverse adjacency map: target_file -> list of source_files that import it
    # incoming[B] = [A1, A2] where A imports B
    incoming_map: Dict[str, List[str]] = {}
    actual_path_casing: Dict[str, str] = {}

    for edge in edges:
        # Support both {"source_file": ..., "target_file": ...} and {"from": ..., "to": ...}
        src = (edge.get("source_file") or edge.get("from") or "").replace("\\", "/").strip().lstrip("./")
        tgt = (edge.get("target_file") or edge.get("to") or "").replace("\\", "/").strip().lstrip("./")
        if not src or not tgt or src == tgt:
            continue

        src_lower = src.lower()
        tgt_lower = tgt.lower()

        actual_path_casing[src_lower] = src
        actual_path_casing[tgt_lower] = tgt

        if tgt_lower not in incoming_map:
            incoming_map[tgt_lower] = []
        if src_lower not in incoming_map[tgt_lower]:
            incoming_map[tgt_lower].append(src_lower)

    # Queue contains tuples of: (current_file_lower, current_depth, traversal_path)
    # traversal_path starts with target and appends each dependent parent
    queue = deque([(normalized_target, 0, [normalized_target])])
    visited: Set[str] = {normalized_target}

    dependents: List[Dict[str, Any]] = []
    depth_counts: Dict[int, int] = {1: 0, 2: 0, 3: 0}

    while queue:
        current, depth, path = queue.popleft()

        if depth >= max_depth:
            continue

        next_depth = depth + 1

        for parent in incoming_map.get(current, []):
            if parent not in visited:
                visited.add(parent)
                parent_path = [parent] + path
                display_path = [actual_path_casing.get(p, p) for p in parent_path]
                display_file = actual_path_casing.get(parent, parent)

                dep_record = {
                    "file": display_file,
                    "depth": next_depth,
                    "relation": "direct" if next_depth == 1 else "transitive",
                    "path": display_path,
                    "evidence": f"imports {actual_path_casing.get(current, current)} (depth {next_depth})"
                }
                dependents.append(dep_record)
                if next_depth in depth_counts:
                    depth_counts[next_depth] += 1

                queue.append((parent, next_depth, parent_path))

    # Sort dependents primarily by depth ascending, then filename
    dependents.sort(key=lambda d: (d["depth"], d["file"]))

    return {
        "target_file": target_file,
        "max_depth": max_depth,
        "total_dependents": len(dependents),
        "depth_breakdown": depth_counts,
        "dependents": dependents
    }
