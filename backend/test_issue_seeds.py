import os
import sys

# Ensure backend root is in sys.path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from dotenv import load_dotenv
load_dotenv()

from app.analysis.issue_seed_finder import localize_issue_seeds
from app.db import LOCAL_WORKSPACE_REPO_ID

def test_phase3():
    print(f"Testing Phase 3 on repo ID: {LOCAL_WORKSPACE_REPO_ID}")

    # Test Case 1: Stack trace input (Expect HIGH confidence)
    stack_trace_input = (
        "Encountered a runtime error during cache retrieval:\n"
        "Traceback (most recent call last):\n"
        "  File \"backend/app/db.py\", line 120, in get_file_content\n"
        "  File \"backend/app/api/routes.py\", line 130, in ingest_repository\n"
        "AttributeError: 'NoneType' object has no attribute 'get'"
    )
    print("\n========================================================")
    print("Test 1: Stack trace input")
    res1 = localize_issue_seeds(LOCAL_WORKSPACE_REPO_ID, stack_trace_input)
    print(f"Confidence Tier: {res1['confidence_tier']} (Score: {res1['confidence_score']})")
    print(f"Extracted Entities: {res1['extracted_entities']}")
    print(f"Top Seeds ({len(res1['seeds'])} found):")
    for s in res1['seeds'][:3]:
        print(f"  -> {s['file']} (Score: {s['score']}) | Signals: {s['signals']} | Evidence: {s['evidence_summary']}")
    assert res1['confidence_tier'] == "HIGH", f"Expected HIGH, got {res1['confidence_tier']}"
    assert any("backend/app/db.py" in s['file'] for s in res1['seeds']), "db.py not found in seeds"

    # Test Case 2: Feature / Bug free text description (Expect HIGH or MID confidence)
    free_text_input = "The vector search embedding calculation fails when generating SentenceTransformer chunks"
    print("\n========================================================")
    print("Test 2: Feature/bug free text description")
    res2 = localize_issue_seeds(LOCAL_WORKSPACE_REPO_ID, free_text_input)
    print(f"Confidence Tier: {res2['confidence_tier']} (Score: {res2['confidence_score']})")
    print(f"Clarifying Question: {res2['clarifying_question']}")
    print(f"Top Seeds ({len(res2['seeds'])} found):")
    for s in res2['seeds'][:3]:
        print(f"  -> {s['file']} (Score: {s['score']}) | Signals: {s['signals']} | Evidence: {s['evidence_summary']}")
    assert len(res2['seeds']) > 0, "No seeds found for free text input"

    # Test Case 3: Vague / Low-confidence input (Expect LOW confidence with clarifying prompt)
    vague_input = "it does not work properly"
    print("\n========================================================")
    print("Test 3: Vague input (Do not guess)")
    res3 = localize_issue_seeds(LOCAL_WORKSPACE_REPO_ID, vague_input)
    print(f"Confidence Tier: {res3['confidence_tier']} (Score: {res3['confidence_score']})")
    print(f"Clarifying Question: {res3['clarifying_question']}")
    assert res3['confidence_tier'] == "LOW", f"Expected LOW, got {res3['confidence_tier']}"
    assert res3['clarifying_question'] is not None, "Clarifying question must be provided for LOW confidence"

    print("\n[SUCCESS] Phase 3 Issue input and seed finding tests passed successfully!")

if __name__ == "__main__":
    test_phase3()
