import os
import re
from typing import List, Dict, Any, Set, Optional, Tuple

from app.config.ranking_weights import (
    WEIGHT_GRAPH_DEPTH,
    WEIGHT_COCHANGE,
    WEIGHT_SEMANTIC,
    MIN_HIDDEN_COUPLING_TOGETHER,
    MIN_HIDDEN_COUPLING_CONFIDENCE,
    MAX_BLAST_RADIUS_DEPTH
)
from app.analysis.reverse_bfs import compute_dependents_bfs
from app.db import get_edges, get_cochange, get_repo_analysis
from app.analysis.dependency_graph import get_all_project_files
from app.analysis.issue_seed_finder import localize_issue_seeds

def build_import_adjacency(edges: List[Dict[str, Any]]) -> Tuple[Dict[str, Set[str]], Dict[str, Set[str]]]:
    """
    Builds forward and reverse adjacency maps from import edges:
    - outgoing[A] = set of files that A imports (A's dependencies)
    - incoming[B] = set of files that import B (B's dependents)
    """
    outgoing: Dict[str, Set[str]] = {}
    incoming: Dict[str, Set[str]] = {}

    for e in edges:
        src = (e.get("source_file") or e.get("from") or "").replace("\\", "/").strip().lstrip("./").lower()
        tgt = (e.get("target_file") or e.get("to") or "").replace("\\", "/").strip().lstrip("./").lower()
        if not src or not tgt or src == tgt:
            continue

        outgoing.setdefault(src, set()).add(tgt)
        incoming.setdefault(tgt, set()).add(src)

    return outgoing, incoming


def are_files_connected_in_graph(file_a: str, file_b: str, outgoing: Dict[str, Set[str]], incoming: Dict[str, Set[str]], max_hop: int = 2) -> bool:
    """
    Checks if file_a and file_b are connected by direct or indirect import relationships
    within max_hop (default: 2 hops in either direction).
    """
    fa = file_a.lower()
    fb = file_b.lower()

    if fa == fb:
        return True

    # 1-hop check
    if fb in outgoing.get(fa, set()) or fa in outgoing.get(fb, set()):
        return True

    # 2-hop check: fa -> mid -> fb or fb -> mid -> fa or fa <- mid -> fb
    if max_hop >= 2:
        # Does A import something that imports B?
        for mid in outgoing.get(fa, set()):
            if fb in outgoing.get(mid, set()):
                return True
        # Does B import something that imports A?
        for mid in outgoing.get(fb, set()):
            if fa in outgoing.get(mid, set()):
                return True

    return False


def find_related_tests(
    candidate_files: List[str],
    all_project_files: Set[str],
    edges: List[Dict[str, Any]],
    cochange_lookup: Dict[str, List[Dict[str, Any]]]
) -> List[Dict[str, Any]]:
    """
    Discovers related test files for the candidate code files using three signals:
    1. Naming convention: test_<name>.py, <name>_test.py, <name>.test.ts(x), <name>.spec.ts(x)
    2. Import relationships: test files that import any of the candidate files
    3. Git co-change: test files that frequently change alongside the candidate files
    """
    test_files: Dict[str, Dict[str, Any]] = {}
    norm_project_files = {pf.replace("\\", "/").strip().lstrip("./").lower(): pf.replace("\\", "/") for pf in all_project_files}

    # Test file regexes
    test_patterns = [
        re.compile(r'(?:^|/)test_([^/]+)\.py$', re.IGNORECASE),
        re.compile(r'(?:^/)([^/]+)_test\.py$', re.IGNORECASE),
        re.compile(r'(?:^/)([^/]+)\.(?:test|spec)\.[jt]sx?$', re.IGNORECASE),
    ]

    # Map candidate basenames
    candidate_map = {}
    for cf in candidate_files:
        cf_norm = cf.replace("\\", "/").strip().lstrip("./")
        base = os.path.basename(cf_norm)
        name_no_ext, _ = os.path.splitext(base)
        candidate_map[name_no_ext.lower()] = cf_norm

    # 1. Naming convention
    for pf_lower, pf_actual in norm_project_files.items():
        base = os.path.basename(pf_lower)
        for pat in test_patterns:
            m = pat.search(pf_lower)
            if m:
                target_base = m.group(1).lower()
                if target_base in candidate_map:
                    target_file = candidate_map[target_base]
                    test_files[pf_actual] = {
                        "file": pf_actual,
                        "match_type": "naming",
                        "for_file": target_file,
                        "evidence": f"Naming convention match for '{os.path.basename(target_file)}'"
                    }

    # 2. Imports: test files that import candidates
    for edge in edges:
        src = (edge.get("source_file") or edge.get("from") or "").replace("\\", "/")
        tgt = (edge.get("target_file") or edge.get("to") or "").replace("\\", "/")
        src_lower = src.lower()

        # Check if src looks like a test file
        is_test_file = "test" in os.path.basename(src_lower) or "/tests/" in src_lower or "/test/" in src_lower
        if is_test_file:
            for cf in candidate_files:
                if tgt.lower() == cf.lower():
                    if src not in test_files:
                        test_files[src] = {
                            "file": src,
                            "match_type": "import",
                            "for_file": cf,
                            "evidence": f"Test imports candidate '{cf}'"
                        }

    # 3. Co-change: test files that commit together with candidates
    for cf in candidate_files:
        cochange_list = cochange_lookup.get(cf.lower(), [])
        for co in cochange_list:
            co_file = co.get("file", "").replace("\\", "/")
            co_lower = co_file.lower()
            if "test" in os.path.basename(co_lower):
                if co_file not in test_files:
                    test_files[co_file] = {
                        "file": co_file,
                        "match_type": "cochange",
                        "for_file": cf,
                        "evidence": f"Co-changed in {co.get('together', 0)} commits with '{cf}'"
                    }

    return list(test_files.values())


def rank_and_build_issue_plan(
    repo_id: str,
    issue_input: str,
    github_token: Optional[str] = None
) -> Dict[str, Any]:
    """
    Executes Phase 4:
    1. Runs Phase 3 seed finding to get verified seeds & confidence tier.
    2. Collects all graph edges and co-change data.
    3. Computes candidate score for each file:
       score = 0.4 * (1 / (1 + graph_depth)) + 0.4 * cochange_confidence + 0.2 * semantic_score
    4. Generates 5 structured output groups:
       - seeds
       - read_order (seeds -> dependencies -> dependents)
       - blast_radius (dependents with depth and path)
       - hidden_coupling (high co-change but 0 import link)
       - tests (naming + import + co-change matches)
    """
    # 1. Localize seeds from Phase 3
    seed_result = localize_issue_seeds(repo_id, issue_input, github_token=github_token)
    seeds = seed_result.get("seeds", [])
    confidence_tier = seed_result.get("confidence_tier", "LOW")
    clarifying_question = seed_result.get("clarifying_question")

    # If confidence is LOW and no seeds found, return early with clarifying prompt
    if confidence_tier == "LOW" and not seeds:
        return {
            "repo_id": repo_id,
            "issue_input": issue_input,
            "issue_title": seed_result.get("issue_title", ""),
            "confidence_tier": "LOW",
            "confidence_score": seed_result.get("confidence_score", 0.0),
            "clarifying_question": clarifying_question,
            "seeds": [],
            "read_order": [],
            "blast_radius": [],
            "hidden_coupling": [],
            "tests": [],
            "ranked_candidates": []
        }

    # 2. Retrieve Graph Edges & Co-change data
    edges = get_edges(repo_id)
    outgoing_map, incoming_map = build_import_adjacency(edges)

    analysis = get_repo_analysis(repo_id)
    project_files = get_all_project_files(analysis.get("file_tree", {})) if analysis else set()

    # Pre-fetch co-change records for all seeds
    cochange_lookup: Dict[str, List[Dict[str, Any]]] = {}
    for s in seeds:
        seed_file = s["file"]
        co_res = get_cochange(repo_id, seed_file)
        cochange_lookup[seed_file.lower()] = co_res.get("cochange", [])

    # 3. Explore Graph Neighborhood for Seeds:
    # - Direct Dependencies (files that seeds import)
    # - Blast Radius / Dependents (files that import seeds up to depth 3)
    seed_files_set = {s["file"].lower(): s for s in seeds}

    direct_dependencies: Dict[str, Dict[str, Any]] = {}
    blast_radius_dependents: Dict[str, Dict[str, Any]] = {}

    for s in seeds:
        sf_lower = s["file"].lower()

        # Dependencies: what does sf import?
        for dep in outgoing_map.get(sf_lower, set()):
            if dep not in seed_files_set and dep not in direct_dependencies:
                direct_dependencies[dep] = {
                    "file": dep,
                    "depth": 1,
                    "imported_by": s["file"],
                    "why": f"Imported by seed '{s['file']}'"
                }

        # Blast radius: reverse BFS
        bfs_data = compute_dependents_bfs(edges, s["file"], max_depth=MAX_BLAST_RADIUS_DEPTH)
        for d in bfs_data.get("dependents", []):
            df_lower = d["file"].lower()
            if df_lower not in seed_files_set and df_lower not in blast_radius_dependents:
                blast_radius_dependents[df_lower] = d

    # 4. Identify Hidden Coupling:
    # Files that co-change with seeds (together >= 3, conf >= 0.3) but have NO import edge
    hidden_coupling_list: List[Dict[str, Any]] = []
    seen_hidden_pairs: Set[Tuple[str, str]] = set()

    for s in seeds:
        sf = s["file"]
        for co in cochange_lookup.get(sf.lower(), []):
            co_file = co.get("file", "")
            together = co.get("together", 0)
            confidence = co.get("confidence", 0.0)

            if together < MIN_HIDDEN_COUPLING_TOGETHER or confidence < MIN_HIDDEN_COUPLING_CONFIDENCE:
                continue

            # Check if linked in import graph
            is_connected = are_files_connected_in_graph(sf, co_file, outgoing_map, incoming_map, max_hop=2)
            if not is_connected:
                pair = (sf.lower(), co_file.lower())
                if pair not in seen_hidden_pairs:
                    seen_hidden_pairs.add(pair)
                    hidden_coupling_list.append({
                        "file": co_file,
                        "coupled_with": sf,
                        "together": together,
                        "commits_a": co.get("commits_a", 0),
                        "confidence": confidence,
                        "evidence": f"Changed together in {together} of {co.get('commits_a', 0)} commits with '{sf}' despite NO direct/indirect import relationship.",
                        "why": "Hidden/Implicit coupling: changes here often accompany modifications to the seed file."
                    })

    # Sort hidden coupling by confidence descending
    hidden_coupling_list.sort(key=lambda x: (x["confidence"], x["together"]), reverse=True)

    # 5. Candidate File Scoring:
    # score = 0.4 * (1 / (1 + graph_depth)) + 0.4 * cochange_confidence + 0.2 * semantic_score
    all_candidate_files: Set[str] = set()
    for s in seeds:
        all_candidate_files.add(s["file"])
    for d in direct_dependencies.values():
        all_candidate_files.add(d["file"])
    for b in blast_radius_dependents.values():
        all_candidate_files.add(b["file"])
    for h in hidden_coupling_list:
        all_candidate_files.add(h["file"])

    ranked_candidates: List[Dict[str, Any]] = []

    for cand in all_candidate_files:
        cand_lower = cand.lower()

        # Calculate graph_depth relative to nearest seed
        if cand_lower in seed_files_set:
            graph_depth = 0
            graph_term = 1.0  # 1 / (1 + 0)
        elif cand_lower in direct_dependencies:
            graph_depth = 1
            graph_term = 0.5  # 1 / (1 + 1)
        elif cand_lower in blast_radius_dependents:
            depth_val = blast_radius_dependents[cand_lower].get("depth", 1)
            graph_depth = depth_val
            graph_term = 1.0 / (1.0 + depth_val)
        else:
            graph_depth = 999
            graph_term = 0.0

        # Calculate co-change confidence (max with any seed)
        cochange_conf = 0.0
        for s in seeds:
            for co in cochange_lookup.get(s["file"].lower(), []):
                if co.get("file", "").lower() == cand_lower:
                    cochange_conf = max(cochange_conf, co.get("confidence", 0.0))

        # Calculate semantic score from Phase 3 seeds if present
        semantic_score = 0.0
        for s in seeds:
            if s["file"].lower() == cand_lower:
                semantic_score = s.get("score", 0.0)
                break

        composite_score = (
            WEIGHT_GRAPH_DEPTH * graph_term +
            WEIGHT_COCHANGE * cochange_conf +
            WEIGHT_SEMANTIC * semantic_score
        )

        ranked_candidates.append({
            "file": cand,
            "composite_score": round(composite_score, 4),
            "graph_depth": graph_depth if graph_depth < 999 else "unlinked",
            "cochange_confidence": round(cochange_conf, 4),
            "semantic_score": round(semantic_score, 4)
        })

    ranked_candidates.sort(key=lambda x: x["composite_score"], reverse=True)

    # 6. Reading Order (Seeds -> Dependencies -> Dependents)
    read_order: List[Dict[str, Any]] = []
    seen_read: Set[str] = set()

    # Step A: Seeds (sorted by score)
    for s in sorted(seeds, key=lambda x: x["score"], reverse=True):
        if s["file"].lower() not in seen_read:
            seen_read.add(s["file"].lower())
            read_order.append({
                "step": len(read_order) + 1,
                "file": s["file"],
                "role": "seed",
                "why": f"Primary seed file localized from issue text ({s.get('evidence_summary', '')})"
            })

    # Step B: Dependencies of seeds (foundational logic imported by seeds)
    for d in direct_dependencies.values():
        if d["file"].lower() not in seen_read:
            seen_read.add(d["file"].lower())
            read_order.append({
                "step": len(read_order) + 1,
                "file": d["file"],
                "role": "dependency",
                "why": f"Foundational dependency imported by seed '{d['imported_by']}'"
            })

    # Step C: Dependents of seeds (callers that consume seeds)
    for b in sorted(blast_radius_dependents.values(), key=lambda x: x.get("depth", 1)):
        if b["file"].lower() not in seen_read:
            seen_read.add(b["file"].lower())
            read_order.append({
                "step": len(read_order) + 1,
                "file": b["file"],
                "role": "dependent",
                "why": f"Downstream consumer ({b.get('evidence', '')})"
            })

    # 7. Related Test Discovery
    candidate_file_paths = [s["file"] for s in seeds] + [d["file"] for d in direct_dependencies.values()]
    related_tests = find_related_tests(candidate_file_paths, project_files, edges, cochange_lookup)

    return {
        "repo_id": repo_id,
        "issue_input": issue_input,
        "issue_title": seed_result.get("issue_title", ""),
        "confidence_tier": confidence_tier,
        "confidence_score": seed_result.get("confidence_score", 0.0),
        "clarifying_question": clarifying_question,
        "weights": {
            "weight_graph_depth": WEIGHT_GRAPH_DEPTH,
            "weight_cochange": WEIGHT_COCHANGE,
            "weight_semantic": WEIGHT_SEMANTIC
        },
        "seeds": seeds,
        "read_order": read_order,
        "blast_radius": list(blast_radius_dependents.values()),
        "hidden_coupling": hidden_coupling_list,
        "tests": related_tests,
        "ranked_candidates": ranked_candidates[:15]
    }
