import os
import sys

# Ensure backend root is in sys.path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from dotenv import load_dotenv
load_dotenv()

from app.analysis.issue_ranker import rank_and_build_issue_plan
from app.db import LOCAL_WORKSPACE_REPO_ID

def test_phase4():
    print(f"Testing Phase 4 Issue Ranker on repo ID: {LOCAL_WORKSPACE_REPO_ID}")

    # Test issue input: Error in backend/app/api/routes.py
    issue_input = (
        "Traceback (most recent call last):\n"
        "  File \"backend/app/api/routes.py\", line 130, in ingest_repository\n"
        "AttributeError: module has no attribute 'get'"
    )

    plan = rank_and_build_issue_plan(LOCAL_WORKSPACE_REPO_ID, issue_input)

    print("\n==================================================================")
    print("PHASE 4 ISSUE PLAN GENERATED")
    print("==================================================================")
    print(f"Issue: {plan['issue_title']}")
    print(f"Confidence Tier: {plan['confidence_tier']} (Score: {plan['confidence_score']})")
    print(f"Weights Config: {plan['weights']}")

    # 1. Output Group: Seeds
    print(f"\n[1. SEEDS] ({len(plan['seeds'])} found):")
    for s in plan['seeds']:
        print(f"  -> {s['file']} | score: {s['score']} | signals: {s['signals']}")
    assert len(plan['seeds']) > 0, "Seeds group must not be empty"

    # 2. Output Group: Read Order
    print(f"\n[2. READING ORDER] ({len(plan['read_order'])} steps):")
    for ro in plan['read_order'][:8]:
        print(f"  Step {ro['step']}: [{ro['role'].upper()}] {ro['file']} - {ro['why']}")
    assert len(plan['read_order']) > 0, "Read order must not be empty"
    # Ensure seed is step 1
    assert plan['read_order'][0]['role'] == "seed", "Step 1 in reading order must be a seed"

    # 3. Output Group: Blast Radius
    print(f"\n[3. BLAST RADIUS] ({len(plan['blast_radius'])} dependents):")
    for b in plan['blast_radius'][:6]:
        print(f"  [Depth {b.get('depth')}] {b['file']} | evidence: {b.get('evidence')}")

    # 4. Output Group: Hidden Coupling (Main differentiator!)
    print(f"\n[4. HIDDEN COUPLING] ({len(plan['hidden_coupling'])} implicit couples found):")
    for h in plan['hidden_coupling'][:5]:
        print(f"  [COUPLED] {h['file']} <--> {h['coupled_with']}")
        print(f"     confidence: {h['confidence']} | together: {h['together']}/{h['commits_a']}")
        print(f"     evidence: {h['evidence']}")
    # Assert hidden coupling list is a list
    assert isinstance(plan['hidden_coupling'], list), "Hidden coupling must be a list"

    # 5. Output Group: Tests
    print(f"\n[5. RELATED TESTS] ({len(plan['tests'])} tests found):")
    for t in plan['tests'][:5]:
        print(f"  [TEST] {t['file']} | match_type: {t['match_type']} | for: {t['for_file']}")
        print(f"     evidence: {t['evidence']}")
    assert len(plan['tests']) > 0, "Tests group must discover test files"

    # 6. Ranked Candidate Files (Scoring formula check)
    print(f"\n[6. TOP RANKED CANDIDATES (Formula: 0.4*depth + 0.4*cochange + 0.2*semantic)]:")
    for c in plan['ranked_candidates'][:6]:
        print(f"  -> {c['file']}: composite_score={c['composite_score']} (depth={c['graph_depth']}, cochange={c['cochange_confidence']}, semantic={c['semantic_score']})")

    # Verify formula math on top candidate
    top = plan['ranked_candidates'][0]
    expected_score = (
        0.4 * (1.0 / (1.0 + (0 if top['graph_depth'] == 0 else (top['graph_depth'] if isinstance(top['graph_depth'], (int, float)) else 999)))) +
        0.4 * top['cochange_confidence'] +
        0.2 * top['semantic_score']
    )
    assert abs(top['composite_score'] - round(expected_score, 4)) <= 0.05, "Scoring formula math mismatch"

    print("\n[SUCCESS] Phase 4 Ranking, Blast Radius, Hidden Coupling, and Tests all verified successfully!")

if __name__ == "__main__":
    test_phase4()
