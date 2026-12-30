"""Playbook loader and lookup tool for Step 2 (Analyze)."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Any

from src.config import PLAYBOOK_PATH


@lru_cache(maxsize=1)
def load_playbook(path: Path = PLAYBOOK_PATH) -> list[dict[str, Any]]:
    """Load the 7-rule Zycus contract playbook from JSON."""
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def get_rule_by_id(rule_id: str) -> dict[str, Any] | None:
    """Return a single playbook rule by its rule_id, or None if not found."""
    for rule in load_playbook():
        if rule["rule_id"] == rule_id:
            return rule
    return None


def lookup_playbook_rules(query: str) -> list[dict[str, Any]]:
    """Look up relevant Zycus playbook rules by topic, category, or keywords.

    Args:
        query: Topic or keywords from the contract clause (e.g., "termination notice",
            "liability cap", "payment", or "all" to list all rules).

    Returns:
        List of matching playbook rule dictionaries with rule_id, title, rule_text,
        and why_it_matters.
    """
    rules = load_playbook()
    q = (query or "").strip().lower()
    if not q or q == "all":
        return [
            {
                "rule_id": r["rule_id"],
                "title": r["title"],
                "category": r["category"],
                "rule_text": r["rule_text"],
                "why_it_matters": r["why_it_matters"],
            }
            for r in rules
        ]

    tokens = [t for t in q.replace(",", " ").split() if len(t) > 2]
    scored: list[tuple[int, dict[str, Any]]] = []
    for r in rules:
        haystack = " ".join(
            [
                r["rule_id"],
                r["title"],
                r["category"],
                r["rule_text"],
                " ".join(r.get("keywords", [])),
            ]
        ).lower()
        score = sum(1 for tok in tokens if tok in haystack)
        if score > 0:
            scored.append((score, r))

    scored.sort(key=lambda x: x[0], reverse=True)
    matched = [r for _, r in scored] if scored else rules
    return [
        {
            "rule_id": r["rule_id"],
            "title": r["title"],
            "category": r["category"],
            "rule_text": r["rule_text"],
            "why_it_matters": r["why_it_matters"],
        }
        for r in matched
    ]
