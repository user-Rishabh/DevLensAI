import os
import json
import tempfile
import glob
from dotenv import load_dotenv
# pyrefly: ignore [missing-import]
from supabase import create_client, Client

_backend_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
load_dotenv(os.path.join(_backend_dir, ".env"), override=False)

supabase_url = os.getenv("SUPABASE_URL")
supabase_key = os.getenv("SUPABASE_KEY")

supabase: Client = None

if not supabase_url or not supabase_key:
    print("[DevLens AI Warning] Supabase credentials (SUPABASE_URL / SUPABASE_KEY) are missing in the environment.")
else:
    try:
        supabase = create_client(supabase_url, supabase_key)
        print("[DevLens AI] Supabase client initialized successfully.")
    except Exception as e:
        print(f"[DevLens AI Error] Failed to initialize Supabase client: {str(e)}")

# Local resilient in-memory caches
LOCAL_FILE_CONTENTS_CACHE: dict[tuple[str, str], str] = {}
LOCAL_SUMMARIES_CACHE: dict[tuple[str, str], dict] = {}
LOCAL_REPO_ANALYSIS_CACHE: dict[str, dict] = {}
LOCAL_COCHANGE_CACHE: dict[str, dict] = {}
LOCAL_EDGES_CACHE: dict[str, list[dict]] = {}

# Local disk cache directory for offline resilience
CACHE_DIR = os.path.join(tempfile.gettempdir(), "devlens_cache")
try:
    os.makedirs(CACHE_DIR, exist_ok=True)
except Exception:
    pass

def save_file_contents(repo_id: str, local_path: str, project_files: set[str]) -> None:
    """
    Reads the raw content of each ingested file, caches it locally in memory and on disk,
    and also attempts to upsert to Supabase table `file_contents`.
    """
    records = []
    repo_cache_dir = os.path.join(CACHE_DIR, repo_id)
    
    for file_rel_path in project_files:
        full_path = os.path.join(local_path, file_rel_path)
        if not os.path.exists(full_path) or not os.path.isfile(full_path):
            continue
            
        try:
            with open(full_path, 'r', encoding='utf-8', errors='ignore') as f:
                content = f.read()
        except OSError:
            continue
            
        # 1. Cache in memory
        LOCAL_FILE_CONTENTS_CACHE[(repo_id, file_rel_path)] = content
        
        # 2. Cache on disk for persistence across restarts
        try:
            disk_file_path = os.path.join(repo_cache_dir, file_rel_path)
            os.makedirs(os.path.dirname(disk_file_path), exist_ok=True)
            with open(disk_file_path, 'w', encoding='utf-8', errors='ignore') as df:
                df.write(content)
        except Exception:
            pass

        records.append({
            "repo_id": repo_id,
            "file_path": file_rel_path,
            "content": content
        })
        
    # 3. Attempt Supabase upload if available
    if supabase is not None and records:
        chunk_size = 100
        for i in range(0, len(records), chunk_size):
            chunk = records[i:i + chunk_size]
            try:
                supabase.table("file_contents").upsert(chunk).execute()
            except Exception as e:
                print(f"[DevLens AI Warning] Could not sync batch to Supabase (using local cache): {str(e)}")
                break

    print(f"[DevLens AI] Ingestion cache complete. Cached {len(records)} files for repo ID: {repo_id}")

LOCAL_WORKSPACE_REPO_ID = "5870b3d97abd0114"

def get_file_content(repo_id: str, file_path: str) -> str | None:
    """
    Resiliently retrieves the content of a file for a specific repository:
    1. Checks in-memory cache
    2. Checks disk cache in temp directory for THIS repository
    3. Checks Supabase if online for THIS repository
    4. Checks active temp clone directory
    5. Falls back to local workspace paths ONLY if analyzing the local DevLens repo itself
    """
    # 1. In-memory cache
    if (repo_id, file_path) in LOCAL_FILE_CONTENTS_CACHE:
        return LOCAL_FILE_CONTENTS_CACHE[(repo_id, file_path)]

    # 2. Local disk cache in temp directory for THIS specific repository
    cached_disk_file = os.path.join(CACHE_DIR, repo_id, file_path)
    if os.path.exists(cached_disk_file) and os.path.isfile(cached_disk_file):
        try:
            with open(cached_disk_file, 'r', encoding='utf-8', errors='ignore') as f:
                content = f.read()
                LOCAL_FILE_CONTENTS_CACHE[(repo_id, file_path)] = content
                return content
        except Exception:
            pass

    # 3. Supabase file_contents for THIS specific repository
    if supabase is not None:
        try:
            res = supabase.table("file_contents")\
                .select("content")\
                .eq("repo_id", repo_id)\
                .eq("file_path", file_path)\
                .execute()
            if res.data and len(res.data) > 0:
                content = res.data[0].get("content") or ""
                LOCAL_FILE_CONTENTS_CACHE[(repo_id, file_path)] = content
                return content
        except Exception as e:
            print(f"[DevLens AI Warning] Supabase file content fetch failed: {str(e)}")

    # 4. Search temp clone directories
    temp_matches = glob.glob(os.path.join(tempfile.gettempdir(), "devlens_*", file_path))
    if temp_matches and os.path.isfile(temp_matches[0]):
        try:
            with open(temp_matches[0], 'r', encoding='utf-8', errors='ignore') as f:
                content = f.read()
                LOCAL_FILE_CONTENTS_CACHE[(repo_id, file_path)] = content
                return content
        except Exception:
            pass

    # 5. Local workspace root fallback ONLY if querying the local DevLens codebase itself
    if repo_id == LOCAL_WORKSPACE_REPO_ID:
        workspace_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
        candidate_ws_path = os.path.join(workspace_root, file_path)
        if os.path.exists(candidate_ws_path) and os.path.isfile(candidate_ws_path):
            try:
                with open(candidate_ws_path, 'r', encoding='utf-8', errors='ignore') as f:
                    content = f.read()
                    LOCAL_FILE_CONTENTS_CACHE[(repo_id, file_path)] = content
                    return content
            except Exception:
                pass

    return None

    return None

def get_cached_file_summary(repo_id: str, file_path: str) -> dict | None:
    """Retrieves cached summary from memory, disk cache, or Supabase."""
    if (repo_id, file_path) in LOCAL_SUMMARIES_CACHE:
        return LOCAL_SUMMARIES_CACHE[(repo_id, file_path)]
        
    # Check local disk cache
    try:
        safe_name = file_path.replace("/", "__").replace("\\", "__") + ".json"
        disk_path = os.path.join(CACHE_DIR, repo_id, "summaries", safe_name)
        if os.path.exists(disk_path):
            with open(disk_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                LOCAL_SUMMARIES_CACHE[(repo_id, file_path)] = data
                return data
    except Exception:
        pass

    if supabase is not None:
        try:
            res = supabase.table("file_summaries")\
                .select("*")\
                .eq("repo_id", repo_id)\
                .eq("file_path", file_path)\
                .execute()
            if res.data and len(res.data) > 0:
                data = res.data[0]
                LOCAL_SUMMARIES_CACHE[(repo_id, file_path)] = data
                return data
        except Exception:
            pass
    return None

def save_file_summary(repo_id: str, file_path: str, summary_data: str | dict, model_used: str) -> None:
    """Caches file summary locally (memory & disk) and syncs to Supabase with structured fields."""
    if isinstance(summary_data, dict):
        purpose = summary_data.get("purpose")
        key_parts = summary_data.get("key_parts")
        connections = summary_data.get("connections")
        summary_text = summary_data.get("summary") or summary_data.get("summary_text") or ""
    else:
        purpose = None
        key_parts = None
        connections = None
        summary_text = str(summary_data)

    record = {
        "summary_text": summary_text,
        "purpose": purpose,
        "key_parts": key_parts,
        "connections": connections,
        "model_used": model_used
    }
    LOCAL_SUMMARIES_CACHE[(repo_id, file_path)] = record
    
    # 2. Persist to disk cache
    try:
        summary_disk_dir = os.path.join(CACHE_DIR, repo_id, "summaries")
        os.makedirs(summary_disk_dir, exist_ok=True)
        safe_name = file_path.replace("/", "__").replace("\\", "__") + ".json"
        with open(os.path.join(summary_disk_dir, safe_name), "w", encoding="utf-8") as f:
            json.dump(record, f)
    except Exception:
        pass

    # 3. Persist to Supabase
    if supabase is not None:
        summary_record = {
            "repo_id": repo_id,
            "file_path": file_path,
            "summary_text": summary_text,
            "model_used": model_used
        }
        if purpose is not None:
            summary_record["purpose"] = purpose
        if key_parts is not None:
            summary_record["key_parts"] = key_parts
        if connections is not None:
            summary_record["connections"] = connections

        try:
            supabase.table("file_summaries").upsert(summary_record).execute()
        except Exception as e:
            # Fallback if table doesn't have the new structured columns yet
            try:
                fallback_record = {
                    "repo_id": repo_id,
                    "file_path": file_path,
                    "summary_text": summary_text,
                    "model_used": model_used
                }
                supabase.table("file_summaries").upsert(fallback_record).execute()
            except Exception as e2:
                print(f"[DevLens AI Warning] Failed to cache summary to Supabase: {str(e2)}")

def save_repo_analysis(repo_id: str, file_tree: dict, dependencies: list, hotspots: list) -> None:
    """
    Saves the analyzed repository metadata in memory, on disk, and attempts Supabase table `repo_analyses`.
    """
    record = {
        "repo_id": repo_id,
        "file_tree": file_tree,
        "dependencies": dependencies,
        "hotspots": hotspots
    }
    
    # 1. In-memory cache
    LOCAL_REPO_ANALYSIS_CACHE[repo_id] = record
    
    # 2. Disk cache
    try:
        analysis_path = os.path.join(CACHE_DIR, f"{repo_id}_analysis.json")
        with open(analysis_path, 'w', encoding='utf-8') as f:
            json.dump(record, f)
    except Exception:
        pass

    # 3. Supabase
    if supabase is not None:
        try:
            db_record = {
                "repo_id": repo_id,
                "file_tree": file_tree
            }
            supabase.table("repo_analyses").upsert(db_record).execute()
            print(f"[DevLens AI] Saved analysis metadata to Supabase for repo ID: {repo_id}")
        except Exception as e:
            print(f"[DevLens AI Warning] Failed to save repo analysis to Supabase (using local cache): {str(e)}")

def get_repo_analysis(repo_id: str) -> dict | None:
    """Retrieves repo analysis metadata from memory, disk, Supabase, or workspace fallback."""
    def refresh_from_workspace() -> dict | None:
        try:
            from app.ingestion.filter import build_file_tree
            from app.analysis.dependency_graph import extract_dependencies
            from app.analysis.git_hotspots import get_hotspots
            
            workspace_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
            file_tree = build_file_tree(workspace_root)
            if file_tree:
                deps = extract_dependencies(workspace_root, file_tree)
                try:
                    spots = get_hotspots(workspace_root)
                except Exception:
                    spots = []
                record = {
                    "repo_id": repo_id,
                    "file_tree": file_tree,
                    "dependencies": deps,
                    "hotspots": spots
                }
                LOCAL_REPO_ANALYSIS_CACHE[repo_id] = record
                analysis_path = os.path.join(CACHE_DIR, f"{repo_id}_analysis.json")
                try:
                    with open(analysis_path, 'w', encoding='utf-8') as wf:
                        json.dump(record, wf)
                except Exception:
                    pass
                return record
        except Exception as e:
            print(f"[DevLens AI Warning] Failed to dynamically generate repo analysis: {str(e)}")
        return None

    data = None
    if repo_id in LOCAL_REPO_ANALYSIS_CACHE:
        data = LOCAL_REPO_ANALYSIS_CACHE[repo_id]
        
    # 1. Check exact repo_id analysis file on disk
    if not data:
        analysis_path = os.path.join(CACHE_DIR, f"{repo_id}_analysis.json")
        if os.path.exists(analysis_path):
            try:
                with open(analysis_path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                    LOCAL_REPO_ANALYSIS_CACHE[repo_id] = data
            except Exception:
                pass
            
    # 2. Check Supabase
    if not data and supabase is not None:
        try:
            res = supabase.table("repo_analyses").select("*").eq("repo_id", repo_id).execute()
            if res.data and len(res.data) > 0:
                data = res.data[0]
                LOCAL_REPO_ANALYSIS_CACHE[repo_id] = data
        except Exception:
            pass

    def clean_obsolete_entries(rec: dict) -> dict:
        if not rec:
            return rec
        # Filter dependencies
        if "dependencies" in rec and isinstance(rec["dependencies"], list):
            rec["dependencies"] = [
                d for d in rec["dependencies"]
                if not any(ob in (d.get("from") or "").lower() or ob in (d.get("to") or "").lower() for ob in ["stage_services", "hackora", "stage1"])
            ]
        # Filter hotspots
        if "hotspots" in rec and isinstance(rec["hotspots"], list):
            rec["hotspots"] = [
                h for h in rec["hotspots"]
                if not any(ob in (h.get("file_path") or "").lower() for ob in ["stage_services", "hackora", "stage1"])
            ]
        return rec

    if data:
        return clean_obsolete_entries(data)

    # Fallback to local workspace ONLY if analyzing the DevLens AI project itself
    if repo_id == LOCAL_WORKSPACE_REPO_ID:
        fresh = refresh_from_workspace()
        if fresh:
            return clean_obsolete_entries(fresh)

    return None


def save_cochange(repo_id: str, records: list[dict], metadata: dict) -> None:
    """
    Persists mined co-change coupling records and metadata to memory, disk cache,
    and the Supabase `cochange` table.
    """
    payload = {
        "repo_id": repo_id,
        "records": records,
        "metadata": metadata
    }
    # 1. In-memory cache
    LOCAL_COCHANGE_CACHE[repo_id] = payload

    # 2. Disk cache for offline resilience
    try:
        repo_cache_dir = os.path.join(CACHE_DIR, repo_id)
        os.makedirs(repo_cache_dir, exist_ok=True)
        cochange_disk_path = os.path.join(repo_cache_dir, "cochange.json")
        with open(cochange_disk_path, "w", encoding="utf-8") as f:
            json.dump(payload, f)
    except Exception as e:
        print(f"[DevLens AI Warning] Failed to write co-change to disk cache: {str(e)}")

    # 3. Supabase upload
    if supabase is not None and records:
        chunk_size = 100
        for i in range(0, len(records), chunk_size):
            batch = records[i:i + chunk_size]
            try:
                supabase.table("cochange").upsert(batch).execute()
            except Exception as e:
                print(f"[DevLens AI Warning] Supabase cochange upsert skipped (stored in local cache): {str(e)}")
                break

    print(f"[DevLens AI] Co-change cache complete. Cached {len(records)} coupling pairs for repo ID: {repo_id}")


def get_cochange(repo_id: str, file_path: str) -> dict:
    """
    Retrieves co-change coupled files for a specific file in a repository.
    Returns matching files with evidence strings, total commit count, and warnings if < 100 commits.
    """
    normalized_file = file_path.replace("\\", "/").strip().lstrip("./")

    cached_payload = LOCAL_COCHANGE_CACHE.get(repo_id)

    # 1. Check local disk cache if not in memory
    if not cached_payload:
        cochange_disk_path = os.path.join(CACHE_DIR, repo_id, "cochange.json")
        if os.path.exists(cochange_disk_path):
            try:
                with open(cochange_disk_path, "r", encoding="utf-8") as f:
                    cached_payload = json.load(f)
                    LOCAL_COCHANGE_CACHE[repo_id] = cached_payload
            except Exception:
                pass

    records: list[dict] = []
    metadata: dict = {}

    if cached_payload:
        records = cached_payload.get("records", [])
        metadata = cached_payload.get("metadata", {})
    elif supabase is not None:
        try:
            res = supabase.table("cochange")\
                .select("*")\
                .eq("repo_id", repo_id)\
                .eq("file_a", normalized_file)\
                .order("confidence", desc=True)\
                .execute()
            if res.data:
                records = res.data
        except Exception as e:
            print(f"[DevLens AI Warning] Supabase cochange query failed: {str(e)}")

    # If no data found yet and this is the local DevLens workspace, dynamically analyze local repo
    if not records and repo_id == LOCAL_WORKSPACE_REPO_ID:
        try:
            from app.analysis.git_cochange import analyze_cochange
            workspace_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
            mined = analyze_cochange(workspace_root, repo_id)
            save_cochange(repo_id, mined["records"], mined["metadata"])
            records = mined["records"]
            metadata = mined["metadata"]
        except Exception as e:
            print(f"[DevLens AI Warning] Dynamic local co-change analysis failed: {str(e)}")

    # Filter records where file_a == normalized_file
    matching = [
        r for r in records
        if r.get("file_a", "").replace("\\", "/").strip().lstrip("./").lower() == normalized_file.lower()
    ]

    # Sort descending by confidence and together count
    matching.sort(key=lambda r: (r.get("confidence", 0), r.get("together", 0)), reverse=True)

    results = []
    for r in matching:
        together = r.get("together", 0)
        commits_a = r.get("commits_a", 0)
        conf = r.get("confidence", 0.0)
        results.append({
            "file": r.get("file_b"),
            "together": together,
            "commits_a": commits_a,
            "confidence": conf,
            "evidence": f"changed together in {together} of {commits_a} commits"
        })

    return {
        "repo_id": repo_id,
        "file": file_path,
        "total_commits_analyzed": metadata.get("total_commits", 0),
        "qualifying_commits": metadata.get("qualifying_commits", 0),
        "warning": metadata.get("warning"),
        "cochange": results
    }


def save_edges(repo_id: str, edges: list[dict]) -> None:
    """
    Persists file-to-file import edges to memory, disk cache, and the Supabase `edges` table.
    """
    LOCAL_EDGES_CACHE[repo_id] = edges

    # 1. Disk cache
    try:
        repo_cache_dir = os.path.join(CACHE_DIR, repo_id)
        os.makedirs(repo_cache_dir, exist_ok=True)
        edges_disk_path = os.path.join(repo_cache_dir, "edges.json")
        with open(edges_disk_path, "w", encoding="utf-8") as f:
            json.dump(edges, f)
    except Exception as e:
        print(f"[DevLens AI Warning] Failed to write edges to disk cache: {str(e)}")

    # 2. Supabase upload
    if supabase is not None and edges:
        chunk_size = 100
        for i in range(0, len(edges), chunk_size):
            batch = edges[i:i + chunk_size]
            try:
                supabase.table("edges").upsert(batch).execute()
            except Exception as e:
                print(f"[DevLens AI Warning] Supabase edges upsert skipped (stored in local cache): {str(e)}")
                break

    print(f"[DevLens AI] Edges cache complete. Cached {len(edges)} import edges for repo ID: {repo_id}")


def get_edges(repo_id: str) -> list[dict]:
    """
    Retrieves file-to-file import edges for a given repository.
    Checks memory -> disk -> Supabase -> local workspace dynamic extraction.
    """
    # 1. In-memory
    if repo_id in LOCAL_EDGES_CACHE:
        return LOCAL_EDGES_CACHE[repo_id]

    # 2. Disk cache
    edges_disk_path = os.path.join(CACHE_DIR, repo_id, "edges.json")
    if os.path.exists(edges_disk_path):
        try:
            with open(edges_disk_path, "r", encoding="utf-8") as f:
                edges = json.load(f)
                LOCAL_EDGES_CACHE[repo_id] = edges
                return edges
        except Exception:
            pass

    # 3. Supabase
    if supabase is not None:
        try:
            res = supabase.table("edges").select("*").eq("repo_id", repo_id).execute()
            if res.data:
                LOCAL_EDGES_CACHE[repo_id] = res.data
                return res.data
        except Exception as e:
            print(f"[DevLens AI Warning] Supabase edges query failed: {str(e)}")

    # 4. Fallback to extracting from local workspace if analyzing DevLens repo
    if repo_id == LOCAL_WORKSPACE_REPO_ID:
        try:
            from app.analysis.treesitter_parser import extract_file_edges_treesitter
            from app.ingestion.filter import build_file_tree
            workspace_root = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
            file_tree = build_file_tree(workspace_root)
            if file_tree:
                edges = extract_file_edges_treesitter(workspace_root, file_tree, repo_id)
                save_edges(repo_id, edges)
                return edges
        except Exception as e:
            print(f"[DevLens AI Warning] Dynamic local edges extraction failed: {str(e)}")

    return []


def get_file_dependents(repo_id: str, file_path: str, max_depth: int = 3) -> dict:
    """
    Computes all downstream dependents of a file using reverse BFS on import edges.
    """
    from app.analysis.reverse_bfs import compute_dependents_bfs
    edges = get_edges(repo_id)
    return compute_dependents_bfs(edges, file_path, max_depth=max_depth)






