"""Step 5: Separate verification call to validate proposed redlines and catch new issues."""

from __future__ import annotations

import re

from src.config import JURISDICTION_PLACEHOLDER
from src.gemini_client import GeminiService
from src.models import CheckResult, Clause
from src.playbook import get_rule_by_id

_VERIFY_SYSTEM = f"""You are a strict independent legal reviewer auditing a proposed contract redline for Zycus (the Customer).
You are given the Original Clause, the Resulting Clause (after applying the redline), the Original Excerpt, and the Proposed Redline.
1. Compare Original Clause vs. Resulting Clause and Original Excerpt vs. Proposed Redline word by word.
2. List every right, term, obligation, or scope that was ADDED, REMOVED, or NARROWED.
3. Check for any leftover contradictions in the Resulting Clause.
4. FAIL (`passed: false`) if:
   - Any right, term, obligation, or scope was added, removed, or narrowed beyond what the playbook rule strictly requires (e.g., adding unrequested qualifiers like "undisputed", or dropping original scope).
   - Leftover text in the Resulting Clause contradicts the redline.
   - For Data Ownership: it fails to preserve original scope (including derivative works) or fails to expressly address the other party's use of the data.
   - For Governing Law/Jurisdiction (R7_GOVERNING_LAW): it invents a specific jurisdiction instead of using the exact placeholder {JURISDICTION_PLACEHOLDER}.
5. Do NOT claim a term was removed if it is present in the Resulting Clause.

Return ONLY valid JSON with keys:
- "added_terms": list of strings (any rights/terms/qualifiers added)
- "removed_terms": list of strings (any rights/terms/scope removed)
- "narrowed_scope": list of strings (any scope narrowed)
- "passed": boolean (true ONLY if it satisfies the rule, has no leftover contradictions, and adds/removes/narrows nothing beyond what the rule requires)
- "notes": concise explanation of pass or exact failure reason for redliner feedback
"""


def filter_false_removed_terms(terms: list[str], resulting_clause: str) -> list[str]:
    """Filter out claimed removed/narrowed terms that are actually present in resulting_clause."""
    norm_result = re.sub(r"\s+", " ", (resulting_clause or "").lower())
    actually_missing: list[str] = []
    for t in terms or []:
        t_clean = re.sub(r"\s+", " ", str(t).strip().lower())
        if not t_clean:
            continue
        if t_clean not in norm_result:
            actually_missing.append(str(t).strip())
    return actually_missing


def verify_redline(
    clause: Clause,
    check: CheckResult,
    original_excerpt: str,
    proposed_redline: str,
    gemini: GeminiService,
    resulting_clause: str = "",
) -> tuple[bool, str]:
    """Verify a proposed redline applied to the full clause. Returns (passed, notes)."""
    if not proposed_redline.strip():
        return False, "Proposed redline was empty."

    effective_resulting = resulting_clause or clause.text
    rule = get_rule_by_id(check.rule_id) or {}
    rule_text = rule.get("rule_text", check.rule_title)

    prompt = (
        f"Playbook Rule ({check.rule_id}): {rule_text}\n\n"
        f"Original Clause {clause.number} ({clause.title}):\n{clause.text}\n\n"
        f"Resulting Clause (after applying redline):\n{effective_resulting}\n\n"
        f"Original Excerpt:\n{original_excerpt}\n\n"
        f"Proposed Redline:\n{proposed_redline}\n\n"
        "Verify whether the Resulting Clause satisfies the rule with no leftover contradictions "
        "and without adding, removing, or narrowing anything beyond what the rule requires."
    )

    payload = gemini.generate_json(
        prompt=prompt,
        system_instruction=_VERIFY_SYSTEM,
        temperature=0.0,
    )
    if not isinstance(payload, dict):
        return False, "Verifier returned malformed JSON."

    passed = bool(payload.get("passed", False))
    added = [str(x).strip() for x in (payload.get("added_terms") or []) if str(x).strip()]
    removed = filter_false_removed_terms(payload.get("removed_terms") or [], effective_resulting)
    narrowed = filter_false_removed_terms(payload.get("narrowed_scope") or [], effective_resulting)

    notes = str(payload.get("notes") or "").strip() or (
        "Verification passed." if passed else "Verification failed."
    )

    # If the verifier failed ONLY due to a false "removed term" claim that Python confirmed is present
    if not passed and not added and not removed and not narrowed:
        orig_removed = payload.get("removed_terms") or []
        orig_narrowed = payload.get("narrowed_scope") or []
        if orig_removed or orig_narrowed:
            passed = True
            notes = "Verification passed (Python confirmed claimed removed/narrowed terms are preserved in resulting clause)."

    if not passed:
        diff_parts = []
        if added:
            diff_parts.append(f"added={added}")
        if removed:
            diff_parts.append(f"removed={removed}")
        if narrowed:
            diff_parts.append(f"narrowed={narrowed}")
        if diff_parts:
            notes = f"{notes} ({'; '.join(diff_parts)})"
    return passed, notes
