import os
import sys

# Ensure backend root is in sys.path
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from dotenv import load_dotenv
load_dotenv()

from app.analysis.git_cochange import analyze_cochange
from app.db import save_cochange, get_cochange, LOCAL_WORKSPACE_REPO_ID

def test_cochange_analysis():
    workspace_root = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
    print(f"Testing co-change mining on: {workspace_root}")

    # Analyze local git history
    result = analyze_cochange(workspace_root, LOCAL_WORKSPACE_REPO_ID)
    records = result["records"]
    meta = result["metadata"]

    print("\n--- Metadata ---")
    print(f"Total commits: {meta['total_commits']}")
    print(f"Qualifying commits: {meta['qualifying_commits']}")
    print(f"Warning: {meta['warning']}")

    print(f"\n--- Total Coupled Pairs (together >= 3, confidence >= 0.3): {len(records)} ---")
    for r in records[:10]:
        print(f"  {r['file_a']} <--> {r['file_b']} | together: {r['together']}/{r['commits_a']} | conf: {r['confidence']}")

    # Save to db/cache
    save_cochange(LOCAL_WORKSPACE_REPO_ID, records, meta)

    # Test query for a file
    test_files = [
        "backend/app/main.py",
        "backend/app/api/routes.py",
        "frontend/src/pages/Home.tsx",
        "frontend/src/components/FileExplainer.tsx"
    ]

    for tf in test_files:
        query_res = get_cochange(LOCAL_WORKSPACE_REPO_ID, tf)
        print(f"\n--- Query for file '{tf}' ---")
        print(f"Found {len(query_res['cochange'])} coupled files:")
        for match in query_res["cochange"][:5]:
            print(f"  -> {match['file']}: {match['evidence']}")

    print("\n[SUCCESS] Co-change test completed successfully!")

if __name__ == "__main__":
    test_cochange_analysis()
