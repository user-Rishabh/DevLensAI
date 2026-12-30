import os
import re
import json
from typing import Dict, Any, List, Set, Tuple, Optional

# System prompt mandated by Phase 5 specification
SYSTEM_PROMPT = """You are a codebase onboarding assistant. You are given structured evidence about a GitHub issue: seed files, reading order, dependents, hidden coupling, and tests. Write a short guide for a contributor.
Rules:
1. Use ONLY files and relationships present in the provided JSON. Never invent a file, function, or relationship.
2. For every claim, cite its evidence, e.g. 'imports X (depth 1)' or 'changed together in 9 of 14 commits'.
3. Clearly separate: Where to look first, Why, What may break, Hidden coupling, Tests to run.
4. If evidence is weak or missing, say so plainly instead of filling the gap.
5. Do not claim to know the root cause. You are localizing, not diagnosing.
6. Keep it concise and in plain language."""

FILE_PATH_REGEX = re.compile(
    r'(?:[a-zA-Z0-9_\-\.]+/)+[a-zA-Z0-9_\-\.]+\.(?:py|tsx?|jsx?|json|sql|html|css|ya?ml|md)|\b[a-zA-Z0-9_\-\.]+\.(?:py|tsx?|jsx?|json|sql)\b',
    re.IGNORECASE
)

# Common words ending with extensions that are not file paths
FALSE_POSITIVE_PATHS: Set[str] = {
    "e.g.", "i.e.", "etc.", "vs.", "al."
}

def extract_valid_files_from_plan(plan_data: Dict[str, Any]) -> Set[str]:
    """
    Extracts the complete whitelist of verified file paths present in the input plan JSON.
    Used to validate the LLM narrative against hallucinations.
    """
    valid_files: Set[str] = set()

    def add_path(p: Optional[str]):
        if p and isinstance(p, str):
            norm = p.replace("\\", "/").strip().lstrip("./").lower()
            if norm and norm not in FALSE_POSITIVE_PATHS:
                valid_files.add(norm)
                # Also add basename for relaxed matching
                valid_files.add(norm.split("/")[-1])

    # 1. Seeds
    for s in plan_data.get("seeds", []):
        add_path(s.get("file"))

    # 2. Read order
    for ro in plan_data.get("read_order", []):
        add_path(ro.get("file"))

    # 3. Blast radius
    for b in plan_data.get("blast_radius", []):
        add_path(b.get("file"))
        for p in b.get("path", []):
            add_path(p)

    # 4. Hidden coupling
    for h in plan_data.get("hidden_coupling", []):
        add_path(h.get("file"))
        add_path(h.get("coupled_with"))

    # 5. Tests
    for t in plan_data.get("tests", []):
        add_path(t.get("file"))
        add_path(t.get("for_file"))

    # 6. Ranked candidates
    for c in plan_data.get("ranked_candidates", []):
        add_path(c.get("file"))

    return valid_files


def validate_plan_writer_output(
    generated_text: str,
    valid_files: Set[str]
) -> Tuple[str, List[str]]:
    """
    Validates that every file path referenced in the LLM response exists in the input JSON.
    Any hallucinated file path is flagged and redacted to enforce deterministic fact grounding.
    """
    flagged: List[str] = []

    def replace_match(match: re.Match) -> str:
        raw = match.group(0)
        norm = raw.replace("\\", "/").strip().strip("'\"`()[]<>:,").lstrip("./").lower()

        # Skip known non-file abbreviations
        if norm in FALSE_POSITIVE_PATHS:
            return raw

        # Check exact or basename match against whitelist
        base_name = norm.split("/")[-1]
        if norm in valid_files or base_name in valid_files:
            return raw

        # Unverified file detected! Flag and redact.
        flagged.append(raw)
        return f"[UNVERIFIED FILE REMOVED: {raw}]"

    # Scan and filter hallucinated file paths
    validated_text = FILE_PATH_REGEX.sub(replace_match, generated_text)
    return validated_text, flagged


def write_issue_plan_guide(plan_data: Dict[str, Any]) -> Dict[str, Any]:
    """
    Executes Phase 5:
    1. Formats the Phase 4 structured plan JSON (never raw code chunks).
    2. Prompts Groq / Gemini with the strict contributor onboarding prompt.
    3. Validates the output: flags or removes any file path not present in input JSON.
    """
    # If confidence is LOW, return clarifying question without LLM generation
    if plan_data.get("confidence_tier") == "LOW" and not plan_data.get("seeds"):
        clarifying_q = plan_data.get("clarifying_question") or "Please provide an error message or steps to reproduce."
        return {
            "guide_markdown": f"### Insufficient Evidence\n\n{clarifying_q}",
            "is_validated": True,
            "hallucinations_detected": [],
            "model_used": "deterministic-rules",
            "confidence_tier": "LOW"
        }

    valid_files = extract_valid_files_from_plan(plan_data)

    # Format structured JSON payload for LLM (omitting large internals)
    filtered_payload = {
        "issue_title": plan_data.get("issue_title"),
        "confidence_tier": plan_data.get("confidence_tier"),
        "confidence_score": plan_data.get("confidence_score"),
        "seeds": [
            {"file": s["file"], "score": s["score"], "signals": s["signals"], "evidence": s.get("evidence_summary")}
            for s in plan_data.get("seeds", [])[:5]
        ],
        "read_order": [
            {"step": r["step"], "file": r["file"], "role": r["role"], "why": r["why"]}
            for r in plan_data.get("read_order", [])[:8]
        ],
        "blast_radius": [
            {"file": b["file"], "depth": b.get("depth"), "relation": b.get("relation"), "evidence": b.get("evidence")}
            for b in plan_data.get("blast_radius", [])[:6]
        ],
        "hidden_coupling": [
            {"file": h["file"], "coupled_with": h["coupled_with"], "confidence": h["confidence"], "evidence": h["evidence"], "why": h.get("why")}
            for h in plan_data.get("hidden_coupling", [])[:5]
        ],
        "tests": [
            {"file": t["file"], "match_type": t["match_type"], "for_file": t["for_file"], "evidence": t["evidence"]}
            for t in plan_data.get("tests", [])[:5]
        ]
    }

    user_prompt = (
        "Here is the structured factual evidence extracted from the codebase for this issue.\n"
        "Generate the contributor guide strictly following the system rules.\n\n"
        f"```json\n{json.dumps(filtered_payload, indent=2)}\n```"
    )

    generated_text = ""
    model_resolved = "unknown"

    # 1. Try Groq (Preferred Llama 3.3 or fast fallback)
    groq_key = os.getenv("GROQ_API_KEY")
    if groq_key:
        try:
            from groq import Groq
            from app.llm.groq_client import execute_groq_chat_completion
            client = Groq(api_key=groq_key)
            messages = [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": user_prompt}
            ]
            resp, model_resolved = execute_groq_chat_completion(
                client,
                messages,
                temperature=0.1,
                max_tokens=1000
            )
            generated_text = resp.choices[0].message.content.strip()
        except Exception as groq_err:
            print(f"[DevLens AI Warning] Groq plan generation failed: {groq_err}. Trying Gemini fallback...")

    # 2. Try Gemini Fallback if Groq failed or not configured
    if not generated_text:
        gemini_key = os.getenv("GEMINI_API_KEY")
        if gemini_key:
            try:
                from app.llm.gemini_repo_summary import call_gemini_flash
                combined = f"{SYSTEM_PROMPT}\n\n{user_prompt}"
                res = call_gemini_flash(combined, gemini_key)
                if isinstance(res, dict) and "answer" in res:
                    generated_text = res["answer"]
                    model_resolved = res.get("_model_resolved", "gemini-2.5-flash")
                elif isinstance(res, str):
                    generated_text = res
                    model_resolved = "gemini-2.5-flash"
            except Exception as gemini_err:
                print(f"[DevLens AI Warning] Gemini plan fallback failed: {gemini_err}")

    # 3. Deterministic Markdown Synthesis Fallback if no LLM responded
    if not generated_text:
        model_resolved = "deterministic-synthesizer"
        generated_text = _build_deterministic_markdown(filtered_payload)

    # 4. Post-generation validation against input JSON whitelist
    validated_guide, flagged_hallucinations = validate_plan_writer_output(generated_text, valid_files)

    return {
        "guide_markdown": validated_guide,
        "is_validated": True,
        "hallucinations_detected": flagged_hallucinations,
        "model_used": model_resolved,
        "confidence_tier": plan_data.get("confidence_tier")
    }


def _build_deterministic_markdown(payload: Dict[str, Any]) -> str:
    """Fallback generator in case external LLM APIs are unreachable."""
    lines = [
        f"### Issue Localization Guide: {payload.get('issue_title', 'Reported Issue')}",
        "",
        "#### 1. Where to Look First",
    ]
    for s in payload.get("seeds", []):
        lines.append(f"- **`{s['file']}`**: {s.get('evidence', 'Identified as primary seed file')}")

    lines.extend([
        "",
        "#### 2. Why",
    ])
    for ro in payload.get("read_order", []):
        lines.append(f"- **Step {ro['step']} (`{ro['file']}`)**: {ro['why']}")

    lines.extend([
        "",
        "#### 3. What May Break (Blast Radius)",
    ])
    if payload.get("blast_radius"):
        for b in payload.get("blast_radius", []):
            lines.append(f"- **`{b['file']}`** (Depth {b.get('depth')}): {b.get('evidence', 'Downstream consumer')}")
    else:
        lines.append("- No downstream dependents identified within 3 hops.")

    lines.extend([
        "",
        "#### 4. Hidden Coupling",
    ])
    if payload.get("hidden_coupling"):
        for h in payload.get("hidden_coupling", []):
            lines.append(f"- **`{h['file']}`** (Coupled with `{h['coupled_with']}`): {h['evidence']}")
    else:
        lines.append("- No unlinked co-changing files detected.")

    lines.extend([
        "",
        "#### 5. Tests to Run",
    ])
    if payload.get("tests"):
        for t in payload.get("tests", []):
            lines.append(f"- **`{t['file']}`** ({t['match_type']}): {t['evidence']}")
    else:
        lines.append("- No direct test files identified for these candidates.")

    return "\n".join(lines)
