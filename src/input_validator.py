"""Pre-analysis input validation for contract text."""

from __future__ import annotations

import re
from dataclasses import dataclass

# Standalone agreement title lines (e.g. "VENDOR SERVICES AGREEMENT", "Master Services Agreement")
_TITLE_LINE_RE = re.compile(
    r"^\s*(?:[A-Z][A-Za-z0-9 &/'-]{0,60}\s+)?"
    r"(?:AGREEMENT|CONTRACT|ADDENDUM|STATEMENT OF WORK|TERMS OF SERVICE|ORDER FORM)\s*$",
    re.IGNORECASE | re.MULTILINE,
)

# Party-definition preamble patterns
_PARTY_DEF_RE = re.compile(
    r"\b(?:is\s+entered\s+into\s+(?:by\s+and\s+)?between|"
    r"entered\s+into\s+between|"
    r"this\s+[a-z\s]{0,30}agreement\s+is\s+made\s+between)\b",
    re.IGNORECASE,
)

# Top-level numbered clause starts (e.g. "1. ...", "2) ...", "Section 1. ...")
_TOP_CLAUSE_NUM_RE = re.compile(
    r"^\s*(?:(?:Section|Article|Clause)\s+)?(\d+)[.)]\s+\S",
    re.IGNORECASE | re.MULTILINE,
)

# General contractual signals (obligations, defined roles, legal concepts)
_CONTRACT_SIGNALS_RE = re.compile(
    r"\b(?:shall|agree[sd]?\s+to|hereby|hereinafter|whereas|party|parties|"
    r"vendor|customer|provider|client|supplier|contractor|"
    r"agreement|contract|indemnif\w*|liabilit\w*|terminat\w*|"
    r"confidential\w*|governing\s+law|jurisdiction|arbitration|"
    r"payment|invoic\w*|warrant\w*|intellectual\s+property|"
    r"auto-?renew\w*|renewal|notice|damages|breach|fees)\b",
    re.IGNORECASE,
)


@dataclass
class InputValidationResult:
    valid: bool
    error_code: str = ""  # "" | "NOT_A_CONTRACT" | "MULTIPLE_CONTRACTS"
    message: str = ""


def validate_contract_input(text: str) -> InputValidationResult:
    """Check that input is a single contract (or clause snippet) before analysis."""
    cleaned = (text or "").strip()
    if not cleaned:
        return InputValidationResult(
            valid=False,
            error_code="NOT_A_CONTRACT",
            message="No contract clauses found",
        )

    # 1. Check for multiple agreements:
    #    a) Repeated standalone agreement titles
    titles = _TITLE_LINE_RE.findall(cleaned)
    if len(titles) >= 2:
        return InputValidationResult(
            valid=False,
            error_code="MULTIPLE_CONTRACTS",
            message="More than one agreement detected (repeated agreement titles). Please submit one contract at a time.",
        )

    #    b) Repeated party-definition preambles
    party_defs = _PARTY_DEF_RE.findall(cleaned)
    if len(party_defs) >= 2:
        return InputValidationResult(
            valid=False,
            error_code="MULTIPLE_CONTRACTS",
            message="More than one agreement detected (repeated party definitions). Please submit one contract at a time.",
        )

    #    c) Top-level clause numbers restarting (e.g. reaching >= 2 then returning to 1)
    nums = [int(m.group(1)) for m in _TOP_CLAUSE_NUM_RE.finditer(cleaned)]
    if nums:
        max_seen = 0
        for n in nums:
            if max_seen >= 2 and n == 1:
                return InputValidationResult(
                    valid=False,
                    error_code="MULTIPLE_CONTRACTS",
                    message="More than one agreement detected (clause numbers restart at 1). Please submit one contract at a time.",
                )
            if n > max_seen:
                max_seen = n

    # 2. Check that input actually looks like a contract or clause snippet
    signals = _CONTRACT_SIGNALS_RE.findall(cleaned)
    has_title = len(titles) >= 1
    has_party_def = len(party_defs) >= 1
    # Require either a title/party definition or at least 2 contractual obligation/legal signals
    if not (has_title or has_party_def or len(signals) >= 2):
        return InputValidationResult(
            valid=False,
            error_code="NOT_A_CONTRACT",
            message="No contract clauses found",
        )

    return InputValidationResult(valid=True)
