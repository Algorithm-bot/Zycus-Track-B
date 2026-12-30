"""Step 1: Segment a contract into preamble and numbered clauses."""

from __future__ import annotations

import re

from src.models import Clause

# Matches numbered clause starts at line beginning, e.g.:
# "1. Term and Termination. ...", "2) Fees and Payment: ...", "Section 3. Liability..."
_CLAUSE_START_RE = re.compile(
    r"^(?:(?:Section|Article|Clause)\s+)?(\d+(?:\.\d+)*)[.)]\s+(.+)$",
    re.IGNORECASE,
)


def _extract_title_and_body(first_line_rest: str) -> str:
    """Extract a short clause title from the start of a numbered clause."""
    # Common pattern: "Term and Termination. This Agreement..." or "Term: This..."
    m = re.match(r"^([A-Z][A-Za-z0-9 &/,_-]{1,60}?)(?:\.|:|\s[-–—])\s+", first_line_rest)
    if m:
        return m.group(1).strip()
    words = first_line_rest.split()
    return " ".join(words[:4]).rstrip(".,:") if words else "Clause"


def segment_contract(contract_text: str) -> tuple[str, list[Clause]]:
    """Split raw contract text into (preamble, list[Clause]).

    Works generally on any numbered contract without relying on sample clause
    numbers or wording.
    """
    text = (contract_text or "").replace("\r\n", "\n").strip()
    if not text:
        return "", []

    lines = text.split("\n")
    preamble_lines: list[str] = []
    clauses: list[Clause] = []

    current_num: str | None = None
    current_title: str = ""
    current_lines: list[str] = []

    for line in lines:
        stripped = line.strip()
        match = _CLAUSE_START_RE.match(stripped)
        if match:
            if current_num is not None:
                clauses.append(
                    Clause(
                        clause_id=f"clause_{current_num}",
                        number=current_num,
                        title=current_title,
                        text="\n".join(current_lines).strip(),
                    )
                )
            current_num = match.group(1)
            rest = match.group(2).strip()
            current_title = _extract_title_and_body(rest)
            current_lines = [stripped]
        else:
            if current_num is None:
                preamble_lines.append(line)
            else:
                if stripped or (current_lines and current_lines[-1] != ""):
                    current_lines.append(stripped)

    if current_num is not None:
        clauses.append(
            Clause(
                clause_id=f"clause_{current_num}",
                number=current_num,
                title=current_title,
                text="\n".join(current_lines).strip(),
            )
        )

    # Fallback: if no numbered clauses were detected, treat non-empty paragraphs as clauses
    if not clauses and text:
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
        for idx, para in enumerate(paragraphs, start=1):
            clauses.append(
                Clause(
                    clause_id=f"clause_{idx}",
                    number=str(idx),
                    title=_extract_title_and_body(para),
                    text=para,
                )
            )
        return "", clauses

    preamble = "\n".join(preamble_lines).strip()
    return preamble, clauses
