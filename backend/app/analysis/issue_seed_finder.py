import os
import re
import json
import urllib.request
import urllib.error
from typing import List, Dict, Any, Optional, Set, Tuple

from app.db import get_repo_analysis, get_file_content, supabase
from app.analysis.dependency_graph import get_all_project_files
from app.search.hybrid_search import hybrid_search

# ---------------------------------------------------------------------------
# Signal 1: Regex Entity Extraction
# ---------------------------------------------------------------------------

# Matches relative or absolute source file paths with recognized extensions
FILE_PATH_REGEX = re.compile(
    r'(?:[a-zA-Z0-9_\-\.]+/)*[a-zA-Z0-9_\-\.]+\.(?:py|tsx?|jsx?|json|sql|html|css|ya?ml|md)',
    re.IGNORECASE
)

# Matches Python traceback frames: File "path/to/file.py", line 123
PY_STACK_FRAME_REGEX = re.compile(
    r'File\s+["\']([^"\']+\.py)["\'],\s+line\s+(\d+)',
    re.IGNORECASE
)

# Matches JS/TS stack frames: at ... (path/to/file.ts:12:34) or at path/to/file.ts:12:34
JS_STACK_FRAME_REGEX = re.compile(
    r'(?:at\s+.*?\s+\(|\bat\s+)([a-zA-Z0-9_\-\./\\]+\.[jt]sx?):(\d+)(?::(\d+))?',
    re.IGNORECASE
)

# Matches function/class definitions and identifiers
SYMBOL_REGEX = re.compile(
    r'`([a-zA-Z_][a-zA-Z0-9_.]*)`|\b(?:def|class)\s+([a-zA-Z_][a-zA-Z0-9_]*)\b|\b([a-zA-Z_][a-zA-Z0-9_]+)\(\)'
)

# Matches common runtime error/exception strings
ERROR_TYPE_REGEX = re.compile(
    r'\b([A-Z][a-zA-Z0-9_]*(?:Error|Exception|Fault|Warning))\b'
)


def extract_explicit_entities(text: str, project_files: Set[str], repo_id: str) -> Dict[str, Any]:
    """
    Extracts file paths, stack trace frames, symbols, and error types using regex.
    CRITICAL RULE: Every extracted file candidate is verified against project_files
    to guarantee that only files actually existing in the indexed repo are returned.
    """
    verified_files: Dict[str, Dict[str, Any]] = {}
    found_symbols: Set[str] = set()
    found_errors: Set[str] = set()

    normalized_project_files = {
        pf.replace("\\", "/").strip().lstrip("./").lower(): pf.replace("\\", "/")
        for pf in project_files
    }

    def verify_and_add_file(candidate: str, signal_name: str, evidence_str: str, base_score: float):
        clean = candidate.replace("\\", "/").strip().strip("'\"()[]<>:").lstrip("./")
        clean_lower = clean.lower()

        # 1. Exact match
        if clean_lower in normalized_project_files:
            actual_path = normalized_project_files[clean_lower]
            _record_seed(actual_path, signal_name, evidence_str, base_score)
            return

        # 2. Suffix match (e.g., "routes.py" matches "backend/app/api/routes.py")
        suffix = f"/{clean_lower}"
        for norm_lower, actual_path in normalized_project_files.items():
            if norm_lower.endswith(suffix):
                _record_seed(actual_path, signal_name, evidence_str, base_score)
                return

    def _record_seed(actual_path: str, signal_name: str, evidence: str, score: float):
        if actual_path not in verified_files:
            verified_files[actual_path] = {
                "file": actual_path,
                "score": score,
                "signals": [signal_name],
                "evidence": [evidence]
            }
        else:
            rec = verified_files[actual_path]
            if signal_name not in rec["signals"]:
                rec["signals"].append(signal_name)
            rec["evidence"].append(evidence)
            rec["score"] = min(1.0, rec["score"] + (score * 0.5))

    # 1. Stack traces (highest confidence signal)
    for match in PY_STACK_FRAME_REGEX.finditer(text):
        file_cand, line_no = match.group(1), match.group(2)
        verify_and_add_file(file_cand, "stack_trace", f"Referenced in Python stack trace (line {line_no})", 0.50)

    for match in JS_STACK_FRAME_REGEX.finditer(text):
        file_cand, line_no = match.group(1), match.group(2)
        verify_and_add_file(file_cand, "stack_trace", f"Referenced in JS/TS stack trace (line {line_no})", 0.50)

    # 2. General file paths
    for match in FILE_PATH_REGEX.finditer(text):
        cand = match.group(0)
        verify_and_add_file(cand, "explicit_file_path", f"Direct file path mention '{cand}'", 0.40)

    # 3. Symbols (functions, classes, backticked code tokens)
    for match in SYMBOL_REGEX.finditer(text):
        sym = match.group(1) or match.group(2) or match.group(3)
        if sym and len(sym) > 2 and sym.lower() not in {"the", "this", "that", "true", "false", "none", "null"}:
            found_symbols.add(sym)

    # 4. Error names
    for match in ERROR_TYPE_REGEX.finditer(text):
        found_errors.add(match.group(1))

    # Cross-reference symbols with code_chunks in database if available
    if found_symbols and supabase is not None:
        try:
            for sym in list(found_symbols)[:10]:
                res = supabase.table("code_chunks")\
                    .select("file_path, name")\
                    .eq("repo_id", repo_id)\
                    .ilike("name", sym)\
                    .limit(3)\
                    .execute()
                if res.data:
                    for row in res.data:
                        fp = row.get("file_path")
                        if fp:
                            verify_and_add_file(fp, "explicit_symbol", f"Defines symbol '{sym}'", 0.30)
        except Exception:
            pass

    return {
        "verified_files": list(verified_files.values()),
        "symbols": list(found_symbols),
        "errors": list(found_errors)
    }


# ---------------------------------------------------------------------------
# Signal 2: Hybrid Search Retrieval Seeds
# ---------------------------------------------------------------------------

def extract_hybrid_search_seeds(query_text: str, repo_id: str, top_k: int = 10) -> List[Dict[str, Any]]:
    """
    Runs existing hybrid search (semantic vector + BM25 keyword + RRF) on the issue text.
    Groups results by file and aggregates relevance scores.
    """
    if not query_text or not query_text.strip():
        return []

    try:
        results = hybrid_search(repo_id, query_text, top_k=top_k)
    except Exception as e:
        print(f"[DevLens AI Warning] Hybrid search failed for issue seeds: {str(e)}")
        return []

    file_scores: Dict[str, Dict[str, Any]] = {}
    for rank, chunk in enumerate(results, start=1):
        fp = chunk.get("file_path")
        if not fp:
            continue
        rrf = chunk.get("rrf_score", 0.0)

        # Normalized score component based on search rank
        rank_weight = max(0.1, 1.0 - (rank * 0.08))

        if fp not in file_scores:
            file_scores[fp] = {
                "file": fp,
                "score": round(rank_weight, 4),
                "rrf_score": rrf,
                "signals": ["hybrid_search"],
                "evidence": [f"Rank #{rank} in hybrid search (RRF: {rrf:.4f})"]
            }
        else:
            file_scores[fp]["score"] = min(1.0, file_scores[fp]["score"] + 0.15)
            file_scores[fp]["evidence"].append(f"Rank #{rank} in hybrid search")

    # Sort descending by score
    sorted_files = sorted(file_scores.values(), key=lambda x: x["score"], reverse=True)
    return sorted_files


# ---------------------------------------------------------------------------
# Signal 3: Past Closed Issues and Fix PRs
# ---------------------------------------------------------------------------

def extract_past_issue_seeds(
    local_path: str,
    query_keywords: List[str],
    project_files: Set[str],
    max_commits: int = 500
) -> List[Dict[str, Any]]:
    """
    Mines past closed fix commits and PR merges in git log that addressed similar problems.
    Extracts the files changed in those fix commits as historical seeds.
    """
    if not os.path.exists(local_path) or not os.path.isdir(local_path) or not query_keywords:
        return []

    import subprocess
    cmd = [
        "git",
        "log",
        f"-n{max_commits}",
        "-M",
        "--name-only",
        "--format=COMMIT_LOG:%H%x00%s"
    ]

    try:
        res = subprocess.run(
            cmd,
            cwd=local_path,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="ignore",
            check=True,
            timeout=30
        )
    except Exception:
        return []

    lines = res.stdout.splitlines()
    matches: Dict[str, Dict[str, Any]] = {}
    current_subject = ""
    is_fix_commit = False

    normalized_keywords = [k.lower() for k in query_keywords if len(k) > 3]

    for line in lines:
        line_str = line.strip()
        if not line_str:
            continue

        if line_str.startswith("COMMIT_LOG:"):
            parts = line_str[len("COMMIT_LOG:"):].split("\x00")
            current_subject = parts[1] if len(parts) > 1 else ""
            subj_lower = current_subject.lower()
            
            # Check if this commit fixed or closed a bug/issue
            is_fix = any(w in subj_lower for w in ["fix", "resolve", "close", "bug", "patch", "repair"])
            # Check keyword overlap with current issue
            has_keyword_match = any(k in subj_lower for k in normalized_keywords)
            is_fix_commit = is_fix and has_keyword_match

        elif is_fix_commit:
            file_norm = line_str.replace("\\", "/").strip().lstrip("./")
            if file_norm in project_files:
                if file_norm not in matches:
                    matches[file_norm] = {
                        "file": file_norm,
                        "score": 0.35,
                        "signals": ["past_fix_pr"],
                        "evidence": [f"Changed in past fix commit: '{current_subject[:60]}'"]
                    }
                else:
                    matches[file_norm]["score"] = min(1.0, matches[file_norm]["score"] + 0.1)

    return list(matches.values())


# ---------------------------------------------------------------------------
# GitHub REST API Issue Fetcher
# ---------------------------------------------------------------------------

def fetch_github_issue(owner: str, repo: str, issue_number: int, token: Optional[str] = None) -> Dict[str, Any]:
    """
    Fetches GitHub issue title, body, labels, and comments via GitHub REST API.
    Handles rate limits, authentication tokens, and missing issues cleanly.
    """
    base_url = f"https://api.github.com/repos/{owner}/{repo}/issues/{issue_number}"
    comments_url = f"https://api.github.com/repos/{owner}/{repo}/issues/{issue_number}/comments"

    github_token = token or os.getenv("GITHUB_TOKEN")
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "DevLens-AI-Issue-Guide",
    }
    if github_token and github_token.strip():
        headers["Authorization"] = f"Bearer {github_token.strip()}"

    # 1. Fetch main issue
    req = urllib.request.Request(base_url, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            issue_data = json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as he:
        if he.code == 404:
            raise ValueError(f"GitHub issue #{issue_number} was not found on repository {owner}/{repo}.")
        elif he.code == 403:
            raise ValueError("GitHub API rate limit exceeded or access forbidden. Please configure GITHUB_TOKEN.")
        else:
            raise ValueError(f"GitHub API error ({he.code}): {he.reason}")
    except Exception as e:
        raise ValueError(f"Failed to connect to GitHub API: {str(e)}")

    title = issue_data.get("title", "")
    body = issue_data.get("body", "") or ""
    labels = [l.get("name", "") for l in issue_data.get("labels", []) if isinstance(l, dict)]

    # 2. Fetch comments (up to 10)
    comments = []
    try:
        comments_req = urllib.request.Request(comments_url, headers=headers)
        with urllib.request.urlopen(comments_req, timeout=10) as c_resp:
            comments_data = json.loads(c_resp.read().decode("utf-8"))
            if isinstance(comments_data, list):
                for c in comments_data[:10]:
                    cb = c.get("body", "")
                    if cb:
                        comments.append(cb)
    except Exception:
        pass

    combined_text = f"Title: {title}\n\nBody:\n{body}\n\nLabels: {', '.join(labels)}"
    if comments:
        combined_text += "\n\nComments:\n" + "\n---\n".join(comments)

    return {
        "owner": owner,
        "repo": repo,
        "number": issue_number,
        "title": title,
        "body": body,
        "labels": labels,
        "comments": comments,
        "combined_text": combined_text
    }


# ---------------------------------------------------------------------------
# Free-Text Query Rewriting (Groq / Gemini)
# ---------------------------------------------------------------------------

def rewrite_free_text_query(free_text: str) -> Dict[str, Any]:
    """
    Uses LLM to rewrite free-text bug descriptions into concrete code search terms.
    RULE: Used for retrieval expansion only; does not invent files or relationships.
    """
    prompt = (
        "You are a code search query optimizer for codebase localization.\n"
        "Given the following user bug description or question, extract 3-5 concrete technical search terms\n"
        "(function names, class names, file extensions, keywords, error codes, module concepts).\n"
        "Return ONLY a JSON object formatted as: {\"search_terms\": [\"term1\", \"term2\"], \"keywords\": [\"kw1\", \"kw2\"]}\n\n"
        f"User Description:\n{free_text}"
    )

    # 1. Try Groq
    groq_key = os.getenv("GROQ_API_KEY")
    if groq_key:
        try:
            from groq import Groq
            from app.llm.groq_client import execute_groq_chat_completion
            client = Groq(api_key=groq_key)
            messages = [
                {"role": "system", "content": "You are a concise code search keyword generator. Respond only in valid JSON."},
                {"role": "user", "content": prompt}
            ]
            resp, _ = execute_groq_chat_completion(client, messages, max_tokens=150, temperature=0.1)
            raw = resp.choices[0].message.content.strip()
            # Extract JSON from response
            m = re.search(r'\{.*\}', raw, re.DOTALL)
            if m:
                return json.loads(m.group(0))
        except Exception:
            pass

    # 2. Try Gemini fallback
    gemini_key = os.getenv("GEMINI_API_KEY")
    if gemini_key:
        try:
            from app.llm.gemini_repo_summary import call_gemini_flash
            res = call_gemini_flash(prompt, gemini_key)
            if isinstance(res, dict) and "search_terms" in res:
                return res
        except Exception:
            pass

    # 3. Deterministic regex fallback if LLMs unavailable
    words = [w for w in re.findall(r'\b[a-zA-Z_][a-zA-Z0-9_-]{3,}\b', free_text)]
    return {
        "search_terms": words[:5],
        "keywords": words[:5]
    }


# ---------------------------------------------------------------------------
# Main Orchestrator: Localize Issue Seeds
# ---------------------------------------------------------------------------

def localize_issue_seeds(
    repo_id: str,
    issue_input: str,
    github_token: Optional[str] = None
) -> Dict[str, Any]:
    """
    Executes Phase 3:
    1. Resolves input (#123, GitHub URL, or free text).
    2. Gathers text context (via GitHub REST API or query rewrite).
    3. Extracts and verifies seeds across 3 signals:
       - Signal 1: Regex entities (file paths, stack traces, symbols). Verified against project_files.
       - Signal 2: Hybrid search (vector + BM25 + RRF).
       - Signal 3: Past closed fix commits / PRs in git log.
    4. Merges signals, computes confidence score, and determines confidence tier:
       - HIGH (>= 0.70): Full plan ready.
       - MID (0.40 - 0.69): Candidate areas + ONE clarifying question.
       - LOW (< 0.40): Asks for error message, reproduction steps, or module.
    """
    analysis = get_repo_analysis(repo_id)
    if not analysis:
        raise ValueError(f"Repository analysis not found for ID: {repo_id}")

    file_tree = analysis.get("file_tree", {})
    project_files = get_all_project_files(file_tree)

    clean_input = issue_input.strip()

    issue_type = "free_text"
    issue_title = clean_input[:80]
    full_text = clean_input
    issue_meta: Dict[str, Any] = {}

    # Check if input is a GitHub URL or #123
    url_match = re.search(r'github\.com/([a-zA-Z0-9_-]+)/([a-zA-Z0-9_.-]+)/issues/(\d+)', clean_input)
    num_match = re.match(r'^#?(\d+)$', clean_input)

    if url_match:
        owner, repo_name, num_str = url_match.group(1), url_match.group(2), url_match.group(3)
        issue_meta = fetch_github_issue(owner, repo_name, int(num_str), token=github_token)
        issue_type = "github_issue"
        issue_title = issue_meta["title"]
        full_text = issue_meta["combined_text"]

    elif num_match:
        num = int(num_match.group(1))
        # Derive owner and repo from analysis / clone info if available
        repo_name_val = analysis.get("repo_name") or "DevLens-AI"
        owner_val = os.getenv("GITHUB_REPO_OWNER") or "user-Rishabh"
        try:
            issue_meta = fetch_github_issue(owner_val, repo_name_val, num, token=github_token)
            issue_type = "github_issue"
            issue_title = issue_meta["title"]
            full_text = issue_meta["combined_text"]
        except Exception as e:
            # If GitHub API call fails, treat as query text with issue number
            full_text = f"Issue #{num}: {clean_input}"

    else:
        # Free-text input: run LLM rewrite for retrieval expansion
        rewritten = rewrite_free_text_query(clean_input)
        expanded_terms = rewritten.get("search_terms", [])
        if expanded_terms:
            full_text = f"{clean_input}\nKeywords: {' '.join(expanded_terms)}"

    # -----------------------------------------------------------------------
    # Signal Extraction
    # -----------------------------------------------------------------------

    # 1. Regex & Explicit Entities (Verified against project_files)
    entity_result = extract_explicit_entities(full_text, project_files, repo_id)
    verified_file_seeds = entity_result["verified_files"]

    # 2. Hybrid Search Seeds (Vector + BM25 + RRF)
    hybrid_seeds = extract_hybrid_search_seeds(full_text, repo_id, top_k=8)

    # 3. Past Fix PR / Commit Seeds
    from app.db import CACHE_DIR
    local_workspace = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    search_keywords = entity_result["symbols"] + entity_result["errors"]
    past_fix_seeds = extract_past_issue_seeds(local_workspace, search_keywords, project_files)

    # -----------------------------------------------------------------------
    # Merge Signals & Compute Confidence
    # -----------------------------------------------------------------------
    merged_seeds: Dict[str, Dict[str, Any]] = {}

    def add_to_merged(seed: Dict[str, Any], weight: float):
        fp = seed["file"]
        if fp not in merged_seeds:
            merged_seeds[fp] = {
                "file": fp,
                "score": seed.get("score", 0.0) * weight,
                "signals": list(seed.get("signals", [])),
                "evidence": list(seed.get("evidence", []))
            }
        else:
            item = merged_seeds[fp]
            for sig in seed.get("signals", []):
                if sig not in item["signals"]:
                    item["signals"].append(sig)
            for ev in seed.get("evidence", []):
                if ev not in item["evidence"]:
                    item["evidence"].append(ev)
            # Boost score with multi-signal agreement
            item["score"] = min(1.0, item["score"] + (seed.get("score", 0.0) * weight) + 0.15)

    # Merge Signal 1 (Explicit Entities have highest weight = 1.0)
    for s in verified_file_seeds:
        add_to_merged(s, weight=1.0)

    # Merge Signal 2 (Hybrid Search weight = 0.8)
    for s in hybrid_seeds:
        add_to_merged(s, weight=0.8)

    # Merge Signal 3 (Past Fixes weight = 0.6)
    for s in past_fix_seeds:
        add_to_merged(s, weight=0.6)

    # Final sorted seeds list
    final_seeds = sorted(merged_seeds.values(), key=lambda x: x["score"], reverse=True)

    # -----------------------------------------------------------------------
    # Seed Confidence Tier
    # -----------------------------------------------------------------------
    max_seed_score = final_seeds[0]["score"] if final_seeds else 0.0
    has_stack_trace = any("stack_trace" in s["signals"] for s in final_seeds)
    has_explicit_file = any("explicit_file_path" in s["signals"] for s in final_seeds)
    has_symbols_or_errors = len(entity_result.get("symbols", [])) > 0 or len(entity_result.get("errors", [])) > 0

    # Detect if query text is purely vague without concrete code anchors
    is_purely_vague = (
        not has_stack_trace
        and not has_explicit_file
        and not has_symbols_or_errors
        and len(clean_input.split()) <= 6
    )

    if is_purely_vague:
        confidence_tier = "LOW"
        max_seed_score = min(0.35, max_seed_score * 0.4)
        clarifying_question = (
            "We could not locate confident seed files for this issue. "
            "Please provide a specific error message, stack trace, or target module name."
        )
    elif has_stack_trace or (has_explicit_file and max_seed_score >= 0.50):
        confidence_tier = "HIGH"
        clarifying_question = None
    elif max_seed_score >= 0.70 and has_symbols_or_errors:
        confidence_tier = "HIGH"
        clarifying_question = None
    elif max_seed_score >= 0.40 and len(final_seeds) >= 1:
        confidence_tier = "MID"
        candidate_modules = list(set(s["file"].split("/")[0] for s in final_seeds[:3]))
        modules_str = " and ".join(candidate_modules) if candidate_modules else "the frontend and backend"
        clarifying_question = (
            f"We identified candidate areas across {modules_str}. "
            "Could you specify which part of the workflow is failing (e.g. backend data processing or frontend display)?"
        )
    else:
        confidence_tier = "LOW"
        clarifying_question = (
            "We could not locate confident seed files for this issue. "
            "Please provide a specific error message, stack trace, or target module name."
        )

    # Format evidence strings nicely
    for s in final_seeds:
        s["score"] = round(s["score"], 4)
        s["evidence_summary"] = "; ".join(s["evidence"][:3])

    return {
        "repo_id": repo_id,
        "issue_input": clean_input,
        "issue_title": issue_title,
        "issue_type": issue_type,
        "confidence_tier": confidence_tier,
        "confidence_score": round(max_seed_score, 4),
        "seeds": final_seeds[:8],
        "clarifying_question": clarifying_question,
        "extracted_entities": {
            "verified_files_count": len(verified_file_seeds),
            "symbols": entity_result["symbols"][:10],
            "errors": entity_result["errors"][:5]
        }
    }
