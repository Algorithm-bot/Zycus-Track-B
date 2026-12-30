"""Step 3: Deterministic Python rule checks and decision assignment."""

from __future__ import annotations

import re

from src.models import CheckResult, DecisionType, ExtractedFact
from src.playbook import get_rule_by_id


def verify_quote_in_clause(exact_quote: str, clause_text: str) -> bool:
    """Return True if exact_quote appears word-for-word in clause_text (whitespace-normalized)."""
    quote = (exact_quote or "").strip()
    if not quote:
        return False
    norm_quote = re.sub(r"\s+", " ", quote)
    norm_clause = re.sub(r"\s+", " ", clause_text or "")
    return norm_quote in norm_clause


def check_fact_against_rule(fact: ExtractedFact, clause_text: str) -> CheckResult:
    """Deterministically evaluate extracted facts against the Zycus playbook in Python."""
    if fact.rule_id == "NO_RULE" or not fact.rule_id:
        risk = fact.unrule_risk_note.strip()
        reason = (
            f"No playbook rule covers this clause. Risk noted: {risk}"
            if risk
            else "No playbook rule covers this clause; not marked as approved."
        )
        return CheckResult(
            rule_id="NO_RULE",
            rule_title="No Applicable Playbook Rule",
            status="NO_RULE",
            severity="negotiate",
            reason=reason,
            quote_verified=verify_quote_in_clause(fact.exact_quote, clause_text),
            needs_redline=False,
            force_human_review=False,
        )

    rule = get_rule_by_id(fact.rule_id)
    if rule is None:
        return CheckResult(
            rule_id=fact.rule_id,
            rule_title="Unknown Rule",
            status="AMBIGUOUS",
            severity="escalate",
            reason=f"Unknown rule ID '{fact.rule_id}' returned during analysis.",
            quote_verified=False,
            needs_redline=False,
            force_human_review=True,
            human_review_reason="Analyzer referenced an unknown rule ID.",
        )

    rule_title = rule["title"]
    default_severity = rule.get("default_severity", "negotiate")
    quote_ok = verify_quote_in_clause(fact.exact_quote, clause_text)

    if fact.is_ambiguous and fact.rule_id != "R7_GOVERNING_LAW":
        return CheckResult(
            rule_id=fact.rule_id,
            rule_title=rule_title,
            status="AMBIGUOUS",
            severity=default_severity,
            reason=fact.ambiguity_reason or f"Clause is ambiguous under {rule_title}.",
            quote_verified=quote_ok,
            needs_redline=False,
            force_human_review=True,
            human_review_reason=fact.ambiguity_reason or "Ambiguous clause language.",
        )

    # --- R1: Liability Cap (12 months exact = COMPLIANT; >12 = DEVIATION; <12 = HUMAN_REVIEW) ---
    if fact.rule_id == "R1_LIABILITY_CAP":
        cap = fact.liability_cap_months
        if cap is None:
            return CheckResult(
                rule_id=fact.rule_id,
                rule_title=rule_title,
                status="AMBIGUOUS",
                severity="escalate",
                reason="Liability cap period could not be determined numerically.",
                quote_verified=quote_ok,
                needs_redline=True,
                force_human_review=True,
                human_review_reason="Uncapped or non-numeric liability cap requires human review.",
            )
        if cap == 12:
            return CheckResult(
                rule_id=fact.rule_id,
                rule_title=rule_title,
                status="COMPLIANT",
                severity="negotiate",
                reason="Liability cap is exactly 12 months of fees paid, meeting the playbook.",
                quote_verified=quote_ok,
                needs_redline=False,
            )
        if cap > 12:
            return CheckResult(
                rule_id=fact.rule_id,
                rule_title=rule_title,
                status="DEVIATION",
                severity="escalate",
                reason=f"Liability cap of {cap:g} months exceeds the 12-month maximum.",
                quote_verified=quote_ok,
                needs_redline=True,
            )
        # cap < 12: Known trap — literally <= 12 months, but under-protects Zycus (Customer)
        return CheckResult(
            rule_id=fact.rule_id,
            rule_title=rule_title,
            status="DEVIATION",
            severity="escalate",
            reason=(
                f"Liability cap is {cap:g} months (< 12 months): literally below the 12-month max, "
                "but under-protects Zycus as Customer; human decision required."
            ),
            quote_verified=quote_ok,
            needs_redline=True,
            force_human_review=True,
            human_review_reason=(
                f"Cap of {cap:g} months is below 12 months; commercial/legal choice needed."
            ),
        )

    # --- R2: Termination for Convenience (>= 30 days) ---
    if fact.rule_id == "R2_TERMINATION_CONVENIENCE":
        days = fact.termination_notice_days
        if days is None:
            return CheckResult(
                rule_id=fact.rule_id,
                rule_title=rule_title,
                status="AMBIGUOUS",
                severity="negotiate",
                reason="Termination for convenience notice period is missing or unclear.",
                quote_verified=quote_ok,
                needs_redline=True,
                force_human_review=True,
                human_review_reason="Missing numeric termination notice days.",
            )
        if days >= 30:
            return CheckResult(
                rule_id=fact.rule_id,
                rule_title=rule_title,
                status="COMPLIANT",
                severity="negotiate",
                reason=f"Termination for convenience notice is {days} days (meets >= 30 days).",
                quote_verified=quote_ok,
                needs_redline=False,
            )
        return CheckResult(
            rule_id=fact.rule_id,
            rule_title=rule_title,
            status="DEVIATION",
            severity="negotiate",
            reason=f"Termination for convenience notice is {days} days, below the 30-day minimum.",
            quote_verified=quote_ok,
            needs_redline=True,
        )

    # --- R3: Auto-Renewal (>= 30 days notice, cancellable without penalty) ---
    if fact.rule_id == "R3_AUTO_RENEWAL":
        days = fact.renewal_notice_days
        no_penalty = fact.cancellable_without_penalty
        issues: list[str] = []
        if days is None:
            issues.append("lacks a clear >= 30-day non-renewal notice period")
        elif days < 30:
            issues.append(f"notice period is {days} days (below the 30-day minimum)")
        if no_penalty is False:
            issues.append("imposes a cancellation penalty")

        if issues:
            return CheckResult(
                rule_id=fact.rule_id,
                rule_title=rule_title,
                status="DEVIATION",
                severity="negotiate",
                reason="Auto-renewal " + " and ".join(issues) + ".",
                quote_verified=quote_ok,
                needs_redline=True,
                force_human_review=(days is None),
                human_review_reason="Auto-renewal notice days not specified." if days is None else "",
            )
        return CheckResult(
            rule_id=fact.rule_id,
            rule_title=rule_title,
            status="COMPLIANT",
            severity="negotiate",
            reason=f"Auto-renewal notice is {days} days without penalty (meets >= 30 days).",
            quote_verified=quote_ok,
            needs_redline=False,
        )

    # --- R4: Data Ownership (Zycus / Customer owns all data; no broad vendor product-use) ---
    if fact.rule_id == "R4_DATA_OWNERSHIP":
        owner = (fact.data_owner or "unclear").lower()
        broad_use = fact.vendor_broad_use
        issues = []
        if owner != "customer":
            issues.append(f"data ownership is assigned to {owner} rather than Zycus (Customer)")
        if broad_use:
            issues.append("grants Vendor broad rights to use data beyond providing the services")
        if not issues:
            return CheckResult(
                rule_id=fact.rule_id,
                rule_title=rule_title,
                status="COMPLIANT",
                severity="escalate",
                reason="All processed data remains the property of Zycus (Customer) with no broad vendor use.",
                quote_verified=quote_ok,
                needs_redline=False,
            )
        return CheckResult(
            rule_id=fact.rule_id,
            rule_title=rule_title,
            status="DEVIATION",
            severity="escalate",
            reason="Data ownership deviation: " + "; ".join(issues) + ".",
            quote_verified=quote_ok,
            needs_redline=True,
        )

    # --- R5: Mutual Indemnification ---
    if fact.rule_id == "R5_INDEMNIFICATION":
        if fact.is_mutual is True:
            return CheckResult(
                rule_id=fact.rule_id,
                rule_title=rule_title,
                status="COMPLIANT",
                severity="escalate",
                reason="Indemnification obligations are mutual.",
                quote_verified=quote_ok,
                needs_redline=False,
            )
        if fact.is_mutual is False:
            return CheckResult(
                rule_id=fact.rule_id,
                rule_title=rule_title,
                status="DEVIATION",
                severity="escalate",
                reason="Indemnification is one-sided in Vendor's favor rather than mutual; scope is a business choice.",
                quote_verified=quote_ok,
                needs_redline=True,
                force_human_review=True,
                human_review_reason="Mutual indemnification scope is a business/legal choice.",
            )
        return CheckResult(
            rule_id=fact.rule_id,
            rule_title=rule_title,
            status="AMBIGUOUS",
            severity="escalate",
            reason="Indemnification mutuality could not be confirmed from the clause.",
            quote_verified=quote_ok,
            needs_redline=True,
            force_human_review=True,
            human_review_reason="Unclear whether indemnification is mutual.",
        )

    # --- R6: Payment Terms (Net 30 or longer) ---
    if fact.rule_id == "R6_PAYMENT_TERMS":
        days = fact.payment_net_days
        if days is None:
            return CheckResult(
                rule_id=fact.rule_id,
                rule_title=rule_title,
                status="AMBIGUOUS",
                severity="escalate",
                reason="Payment term days could not be determined.",
                quote_verified=quote_ok,
                needs_redline=True,
                force_human_review=True,
                human_review_reason="Non-numeric or missing payment term days.",
            )
        if days >= 30:
            return CheckResult(
                rule_id=fact.rule_id,
                rule_title=rule_title,
                status="COMPLIANT",
                severity="escalate",
                reason=f"Payment terms are Net {days} (meets Net 30 or longer).",
                quote_verified=quote_ok,
                needs_redline=False,
            )
        return CheckResult(
            rule_id=fact.rule_id,
            rule_title=rule_title,
            status="DEVIATION",
            severity="escalate",
            reason=f"Payment terms are Net {days}, shorter than the Net 30 minimum.",
            quote_verified=quote_ok,
            needs_redline=True,
        )

    # --- R7: Governing Law & Jurisdiction (never invent a jurisdiction) ---
    if fact.rule_id == "R7_GOVERNING_LAW":
        jtype = (fact.jurisdiction_type or "unspecified").lower()
        jtext = (fact.jurisdiction_text or "").strip()
        if jtype in ("neutral", "customer"):
            desc = f" ({jtext})" if jtext else ""
            return CheckResult(
                rule_id=fact.rule_id,
                rule_title=rule_title,
                status="COMPLIANT",
                severity="negotiate",
                reason=f"Governing law/jurisdiction is {jtype}{desc}.",
                quote_verified=quote_ok,
                needs_redline=False,
            )
        if jtype == "named":
            desc = jtext or "a specific jurisdiction"
            return CheckResult(
                rule_id=fact.rule_id,
                rule_title=rule_title,
                status="AMBIGUOUS",
                severity="negotiate",
                reason=f"Clause names {desc}; confirm whether this jurisdiction is acceptable for Zycus.",
                quote_verified=quote_ok,
                needs_redline=False,
                force_human_review=True,
                human_review_reason="Human confirmation needed for named jurisdiction.",
            )
        if jtype == "vendor":
            desc = f" ({jtext})" if jtext else ""
            return CheckResult(
                rule_id=fact.rule_id,
                rule_title=rule_title,
                status="DEVIATION",
                severity="negotiate",
                reason=f"Clause ties governing law/jurisdiction to Vendor{desc}; human must select a neutral or Zycus-favorable jurisdiction.",
                quote_verified=quote_ok,
                needs_redline=True,
                force_human_review=True,
                human_review_reason="Business/legal choice required to select jurisdiction placeholder.",
            )
        return CheckResult(
            rule_id=fact.rule_id,
            rule_title=rule_title,
            status="DEVIATION",
            severity="negotiate",
            reason="Governing law/jurisdiction is unspecified; human must select a neutral or Zycus-favorable jurisdiction.",
            quote_verified=quote_ok,
            needs_redline=True,
            force_human_review=True,
            human_review_reason="Business/legal choice required to select jurisdiction placeholder.",
        )

    return CheckResult(
        rule_id=fact.rule_id,
        rule_title=rule_title,
        status="AMBIGUOUS",
        severity="escalate",
        reason="Unhandled rule check; routed to human review.",
        quote_verified=quote_ok,
        needs_redline=False,
        force_human_review=True,
        human_review_reason="Rule check not implemented.",
    )


def assign_decision(
    check: CheckResult,
    verification_passed: bool | None = None,
    has_error: bool = False,
) -> DecisionType:
    """Assign final decision strictly in Python code (never by model confidence)."""
    if has_error:
        return "HUMAN_REVIEW"
    if check.status == "NO_RULE":
        return "NO_RULE"
    if check.force_human_review or check.status == "AMBIGUOUS":
        return "HUMAN_REVIEW"
    if not check.quote_verified:
        return "HUMAN_REVIEW"
    if check.status == "COMPLIANT":
        return "COMPLIANT"
    if check.status == "DEVIATION":
        if verification_passed is True:
            return "AUTO_SUGGEST"
        return "HUMAN_REVIEW"
    return "HUMAN_REVIEW"
