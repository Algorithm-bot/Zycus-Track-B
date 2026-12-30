"""Step 2: Analyze each clause using the playbook lookup tool and extract verbatim quotes & facts."""

from __future__ import annotations

from typing import Any

from src.gemini_client import GeminiService
from src.models import Clause, ExtractedFact
from src.playbook import lookup_playbook_rules

_ANALYZE_SYSTEM = """You are a contract analysis assistant representing Zycus (the Customer).
You will be given:
- A single target contract clause to analyze.
- Candidate Zycus playbook rules retrieved by the playbook lookup tool.
- The full contract text for cross-clause context.

Instructions:
1. Account for EVERY distinct obligation, right, liability/damages limit, or restriction in the target clause.
2. **One rule violation = one finding covering all related text.** Match each applicable playbook rule to ALL text in the target clause that relates to that rule. In particular, ANY sentence or phrase about data ownership, derivative works, OR how either party may use/process/retain data belongs inside the single `R4_DATA_OWNERSHIP` finding (with `exact_quote` covering all such sentences) — NEVER emit a separate `NO_RULE` finding for a data-use sentence.
3. For any genuinely UNRELATED obligation, right, or restriction in the target clause that NO playbook rule covers (e.g., late payment interest in a payment clause, consequential/indirect damages exclusions in a liability clause, confidentiality, boilerplate), emit its OWN separate entry with `rule_id`: "NO_RULE", its own `exact_quote` from the target clause, and any risk in `unrule_risk_note`.
4. When writing `unrule_risk_note` for a `NO_RULE` finding, check the FULL CONTRACT context first — NEVER report a term or protection as missing if it is already present elsewhere in the contract.
5. For `R7_GOVERNING_LAW`: set `jurisdiction_type` to `"vendor"` ONLY if the clause explicitly ties jurisdiction to the Vendor/Provider; set `"named"` if a specific state/country/city is named; set `"neutral"` if explicitly mutually neutral; set `"customer"` if explicitly Customer/Zycus; set `"unspecified"` if omitted/blank. Copy the jurisdiction phrase into `jurisdiction_text`.
6. For every entry, extract ONLY factual values and an EXACT, word-for-word `exact_quote` copied verbatim from the target clause text. Do NOT judge compliance yourself.

Return ONLY valid JSON (no markdown fences) as an object with key `"findings"`, containing a list of objects with these fields:
- "rule_id": string (exact rule_id from playbook, or "NO_RULE")
- "exact_quote": string (verbatim substring from the target clause text)
- "termination_notice_days": integer or null
- "renewal_notice_days": integer or null
- "cancellable_without_penalty": boolean or null
- "payment_net_days": integer or null
- "liability_cap_months": number or null (convert words like "THREE (3) MONTHS" to 3)
- "is_mutual": boolean or null (for indemnification)
- "data_owner": "customer" | "vendor" | "shared" | "unclear" | null
- "vendor_broad_use": boolean or null (true if vendor can use data to improve products/services generally)
- "jurisdiction_type": "vendor" | "named" | "neutral" | "customer" | "unspecified" | null
- "jurisdiction_text": string or null
- "is_ambiguous": boolean
- "ambiguity_reason": string
- "unrule_risk_note": string
"""


def _to_int(val: Any) -> int | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        return int(round(float(val)))
    except (TypeError, ValueError):
        return None


def _to_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


def _to_bool(val: Any) -> bool | None:
    if isinstance(val, bool):
        return val
    return None


def analyze_clause(
    clause: Clause,
    gemini: GeminiService,
    full_contract_text: str = "",
) -> list[ExtractedFact]:
    """Analyze a single clause using lookup_playbook_rules and Gemini JSON extraction."""
    import json

    candidate_rules = lookup_playbook_rules(f"{clause.title} {clause.text}")
    rules_json = json.dumps(candidate_rules, indent=2)
    context_block = (
        f"FULL CONTRACT CONTEXT (for cross-clause NO_RULE checks):\n{full_contract_text}\n\n"
        if full_contract_text.strip()
        else ""
    )

    prompt = (
        f"Analyze Clause {clause.number} ({clause.title}) for Zycus (Customer).\n\n"
        f"{context_block}"
        f"CANDIDATE PLAYBOOK RULES (from lookup_playbook_rules):\n{rules_json}\n\n"
        f"TARGET CLAUSE TEXT:\n{clause.text}"
    )
    payload = gemini.generate_json(
        prompt=prompt,
        system_instruction=_ANALYZE_SYSTEM,
        tools=None,
        temperature=0.0,
    )

    items = payload.get("findings", []) if isinstance(payload, dict) else payload
    if not isinstance(items, list) or not items:
        return [
            ExtractedFact(
                rule_id="NO_RULE",
                exact_quote=clause.text[:160],
                unrule_risk_note="Analyzer returned no structured findings for this clause.",
            )
        ]

    facts: list[ExtractedFact] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        facts.append(
            ExtractedFact(
                rule_id=str(item.get("rule_id") or "NO_RULE").strip(),
                exact_quote=str(item.get("exact_quote") or "").strip(),
                termination_notice_days=_to_int(item.get("termination_notice_days")),
                renewal_notice_days=_to_int(item.get("renewal_notice_days")),
                cancellable_without_penalty=_to_bool(item.get("cancellable_without_penalty")),
                payment_net_days=_to_int(item.get("payment_net_days")),
                liability_cap_months=_to_float(item.get("liability_cap_months")),
                is_mutual=_to_bool(item.get("is_mutual")),
                data_owner=item.get("data_owner"),
                vendor_broad_use=_to_bool(item.get("vendor_broad_use")),
                jurisdiction_type=item.get("jurisdiction_type"),
                jurisdiction_text=item.get("jurisdiction_text"),
                is_ambiguous=bool(item.get("is_ambiguous", False)),
                ambiguity_reason=str(item.get("ambiguity_reason") or "").strip(),
                unrule_risk_note=str(item.get("unrule_risk_note") or "").strip(),
            )
        )

    return facts or [
        ExtractedFact(
            rule_id="NO_RULE",
            exact_quote=clause.text[:160],
            is_ambiguous=True,
            ambiguity_reason="No valid fact objects parsed from analyzer output.",
        )
    ]
