"""Data models for the 5-step contract redlining pipeline."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Literal, Optional

DecisionType = Literal["AUTO_SUGGEST", "HUMAN_REVIEW", "NO_RULE", "COMPLIANT"]
SeverityType = Literal["escalate", "negotiate"]
UserActionType = Literal["pending", "accepted", "rejected", "edited"]


@dataclass
class Clause:
    """A segmented numbered clause from a contract."""

    clause_id: str
    number: str
    title: str
    text: str


@dataclass
class ExtractedFact:
    """Structured facts extracted by Step 2 (Analyze) for one rule match on a clause."""

    rule_id: str  # e.g. "R1_LIABILITY_CAP" or "NO_RULE"
    exact_quote: str = ""
    termination_notice_days: Optional[int] = None
    renewal_notice_days: Optional[int] = None
    cancellable_without_penalty: Optional[bool] = None
    payment_net_days: Optional[int] = None
    liability_cap_months: Optional[float] = None
    is_mutual: Optional[bool] = None
    data_owner: Optional[str] = None  # "customer" | "vendor" | "shared" | "unclear"
    vendor_broad_use: Optional[bool] = None
    jurisdiction_type: Optional[str] = None  # "vendor" | "neutral" | "customer" | "unspecified"
    jurisdiction_text: Optional[str] = None
    is_ambiguous: bool = False
    ambiguity_reason: str = ""
    unrule_risk_note: str = ""


@dataclass
class CheckResult:
    """Deterministic Python check result from Step 3 (Check)."""

    rule_id: str
    rule_title: str
    status: Literal["COMPLIANT", "DEVIATION", "AMBIGUOUS", "NO_RULE"]
    severity: SeverityType
    reason: str
    quote_verified: bool
    needs_redline: bool = False
    force_human_review: bool = False
    human_review_reason: str = ""


@dataclass
class Finding:
    """Final finding combining Steps 2-5 and code-assigned decision."""

    finding_id: str
    clause_number: str
    clause_title: str
    clause_text: str
    rule_id: str
    rule_title: str
    exact_quote: str
    quote_verified: bool
    decision: DecisionType
    severity: SeverityType
    reason: str
    original_excerpt: str = ""
    proposed_redline: str = ""
    verification_passed: Optional[bool] = None
    verification_notes: str = ""
    retry_count: int = 0
    error: str = ""
    user_action: UserActionType = "pending"
    edited_redline: str = ""


@dataclass
class PipelineResult:
    """Full output of a pipeline run."""

    model_name: str
    preamble: str
    clauses: list[Clause] = field(default_factory=list)
    findings: list[Finding] = field(default_factory=list)
    step_logs: list[str] = field(default_factory=list)
    api_calls: int = 0
    validation_error: str = ""
