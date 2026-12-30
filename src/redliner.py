"""Step 4: Propose minimal-diff redline replacement language for deviations."""

from __future__ import annotations

import re

from src.config import JURISDICTION_PLACEHOLDER
from src.gemini_client import GeminiService
from src.models import CheckResult, Clause
from src.playbook import get_rule_by_id

_REDLINE_SYSTEM = f"""You are a commercial contracts counsel redlining a vendor agreement on behalf of Zycus (the Customer).
Propose replacement language for the specific deviating excerpt, changing as little of the original wording as possible.
Rules:
- Keep the counterparty's structure, defined terms ("Vendor", "Customer", "Agreement"), and style.
- Fix ONLY what the playbook rule requires — do NOT add unrequested qualifiers, carve-outs, or conditions (e.g., do not add words like "undisputed" or new exceptions unless required by the rule), and do NOT drop or narrow existing scope.
- Replace ALL related deviating text for the rule in one coherent `original_excerpt` -> `proposed_redline` pair (so no conflicting sentence remains in the clause).
- For Data Ownership rules (R4_DATA_OWNERSHIP): preserve ALL categories of data and outputs in the original scope (including derivative works, insights, etc.) and expressly address the counterparty's permitted or prohibited use of the data.
- For Mutual Indemnification rules (R5_INDEMNIFICATION): make indemnification mutual so each party indemnifies the other for claims arising from that indemnifying party's own acts, omissions, or breach.
- For Governing Law / Jurisdiction (R7_GOVERNING_LAW): NEVER invent or guess a state, country, or city. Always use the exact placeholder: {JURISDICTION_PLACEHOLDER}
- Return ONLY valid JSON with keys:
  - "original_excerpt": exact substring from the clause being replaced
  - "proposed_redline": replacement wording for that excerpt
"""


def apply_redline_to_clause(
    clause_text: str,
    original_excerpt: str,
    proposed_redline: str,
) -> tuple[str, bool]:
    """Apply proposed_redline in place of original_excerpt within clause_text.

    Returns (resulting_clause_text, applied_successfully).
    """
    if not clause_text or not original_excerpt or not proposed_redline:
        return clause_text, False

    if original_excerpt in clause_text:
        return clause_text.replace(original_excerpt, proposed_redline, 1), True

    # Fallback: whitespace-normalized match
    tokens = original_excerpt.strip().split()
    if not tokens:
        return clause_text, False
    pattern = r"\s+".join(re.escape(t) for t in tokens)
    new_text, count = re.subn(pattern, lambda _: proposed_redline, clause_text, count=1)
    return (new_text, True) if count == 1 else (clause_text, False)


def propose_redline(
    clause: Clause,
    check: CheckResult,
    exact_quote: str,
    gemini: GeminiService,
    verifier_feedback: str = "",
) -> tuple[str, str]:
    """Generate (original_excerpt, proposed_redline) for a deviating finding."""
    rule = get_rule_by_id(check.rule_id) or {}
    rule_text = rule.get("rule_text", check.rule_title)

    feedback_block = (
        f"\nPREVIOUS VERIFICATION FEEDBACK TO FIX:\n{verifier_feedback}\n"
        if verifier_feedback
        else ""
    )

    prompt = (
        f"Clause {clause.number} ({clause.title}):\n{clause.text}\n\n"
        f"Target Excerpt:\n{exact_quote or clause.text}\n\n"
        f"Playbook Rule ({check.rule_id}): {rule_text}\n"
        f"Deviation Found: {check.reason}\n"
        f"{feedback_block}"
        "Propose the minimal replacement wording for the target excerpt."
    )

    payload = gemini.generate_json(
        prompt=prompt,
        system_instruction=_REDLINE_SYSTEM,
        temperature=0.1,
    )
    if isinstance(payload, list) and payload and isinstance(payload[0], dict):
        payload = payload[0]
    if not isinstance(payload, dict):
        return exact_quote or clause.text, ""

    orig = str(payload.get("original_excerpt") or exact_quote or clause.text).strip()
    redline = str(
        payload.get("proposed_redline")
        or payload.get("redline")
        or payload.get("replacement")
        or ""
    ).strip()
    return orig, redline
