import sys
import os
import json

# Ensure backend root is on sys.path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from app.llm.plan_writer import (
    write_issue_plan_guide,
    validate_plan_writer_output,
    extract_valid_files_from_plan
)

def test_plan_writer():
    print("=== Testing Phase 5: LLM Plan Writer & Validation ===")

    # 1. Test Whitelist Extraction & Validation Redaction
    mock_plan = {
        "issue_title": "Fix Tree-sitter import resolution in TypeScript files",
        "confidence_tier": "HIGH",
        "confidence_score": 0.95,
        "seeds": [
            {"file": "backend/app/analysis/treesitter_parser.py", "score": 0.95, "signals": ["regex"], "evidence_summary": "Matched parser"}
        ],
        "read_order": [
            {"step": 1, "file": "backend/app/analysis/treesitter_parser.py", "role": "seed", "why": "Contains TS AST logic"},
            {"step": 2, "file": "backend/app/analysis/reverse_bfs.py", "role": "dependency", "why": "Imports treesitter_parser"}
        ],
        "blast_radius": [
            {"file": "backend/app/api/routes.py", "depth": 2, "relation": "dependent", "evidence": "Depends on reverse_bfs"}
        ],
        "hidden_coupling": [
            {
                "file": "frontend/src/pages/Home.tsx",
                "coupled_with": "backend/app/api/routes.py",
                "confidence": 0.85,
                "evidence": "Changed together in 18 commits without code import",
                "why": "Unlinked co-change"
            }
        ],
        "tests": [
            {"file": "backend/test_edges_bfs.py", "match_type": "naming", "for_file": "backend/app/analysis/reverse_bfs.py", "evidence": "Direct test suite"}
        ],
        "ranked_candidates": [
            {"file": "backend/app/analysis/treesitter_parser.py", "score": 0.95}
        ]
    }

    valid_files = extract_valid_files_from_plan(mock_plan)
    print(f"Verified files extracted ({len(valid_files)} items):")
    for vf in sorted(list(valid_files))[:6]:
        print(f"  - {vf}")

    # Test hallucination detection
    hallucinated_text = (
        "Start by inspecting backend/app/analysis/treesitter_parser.py because it parses imports.\n"
        "Also be sure to update nonexistent/fake_service.py and backend/phantom_file.ts as they might break.\n"
        "Finally check frontend/src/pages/Home.tsx for hidden coupling."
    )
    validated_output, flagged = validate_plan_writer_output(hallucinated_text, valid_files)
    print(f"\nHallucination check on simulated text:")
    print(f"Flagged items ({len(flagged)}): {flagged}")
    print(f"Validated text:\n{validated_output}")

    assert len(flagged) >= 2, "Should have flagged nonexistent files"
    assert "fake_service.py" in str(flagged)
    assert "[UNVERIFIED FILE REMOVED" in validated_output

    # 2. Test Full Plan Writer with Real LLM / Fallback
    print("\nExecuting write_issue_plan_guide...")
    res = write_issue_plan_guide(mock_plan)
    print(f"Model used: {res.get('model_used')}")
    print(f"Validated: {res.get('is_validated')}")
    print(f"Hallucinations flagged: {res.get('hallucinations_detected')}")
    print("\n--- Generated Guide Markdown ---")
    print(res.get("guide_markdown"))
    print("--------------------------------")

    assert res.get("is_validated") is True
    assert len(res.get("guide_markdown", "")) > 50

    # 3. Test LOW confidence handling
    low_plan = {
        "confidence_tier": "LOW",
        "confidence_score": 0.2,
        "seeds": [],
        "clarifying_question": "Could you provide the exact error message or stack trace?"
    }
    low_res = write_issue_plan_guide(low_plan)
    print("\nTesting LOW confidence plan response:")
    print(low_res.get("guide_markdown"))
    assert "Could you provide" in low_res.get("guide_markdown")
    assert low_res.get("confidence_tier") == "LOW"

    print("\n>>> Phase 5 tests PASSED successfully! <<<")

if __name__ == "__main__":
    test_plan_writer()
