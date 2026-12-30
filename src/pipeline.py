"""End-to-end 5-step contract redlining pipeline orchestrator."""

from __future__ import annotations

from typing import Callable

from src.analyzer import analyze_clause
from src.checker import assign_decision, check_fact_against_rule
from src.config import DEFAULT_MODEL
from src.gemini_client import GeminiError, GeminiService
from src.input_validator import validate_contract_input
from src.models import Clause, Finding, PipelineResult
from src.redliner import apply_redline_to_clause, propose_redline
from src.segmenter import segment_contract
from src.verifier import verify_redline

ProgressCallback = Callable[[str, str], None]


def run_pipeline(
    contract_text: str,
    model_name: str = DEFAULT_MODEL,
    api_key: str | None = None,
    on_progress: ProgressCallback | None = None,
) -> PipelineResult:
    """Execute Steps 1-5 on a contract and return a PipelineResult."""
    logs: list[str] = []

    def log(step: str, msg: str) -> None:
        entry = f"[{step}] {msg}"
        logs.append(entry)
        if on_progress:
            on_progress(step, msg)

    # Step 0: Input validation
    validation = validate_contract_input(contract_text)
    if not validation.valid:
        log("Input Check", validation.message)
        return PipelineResult(
            model_name=model_name,
            preamble="",
            clauses=[],
            findings=[],
            step_logs=logs,
            api_calls=0,
            validation_error=validation.message,
        )

    # Step 1: Segment
    log("Step 1: Segment", "Splitting contract into numbered clauses...")
    preamble, clauses = segment_contract(contract_text)
    log("Step 1: Segment", f"Found {len(clauses)} numbered clause(s).")

    result = PipelineResult(
        model_name=model_name,
        preamble=preamble,
        clauses=clauses,
        step_logs=logs,
    )
    if not clauses:
        return result

    gemini = GeminiService(
        model_name=model_name,
        api_key=api_key,
        on_retry=lambda msg: log("Retry", msg),
    )

    findings: list[Finding] = []
    finding_idx = 0

    for clause in clauses:
        clause_findings: list[Finding] = []
        # Step 2: Analyze
        log("Step 2: Analyze", f"Analyzing Clause {clause.number} ({clause.title}) with playbook tool...")
        try:
            facts = analyze_clause(clause, gemini, full_contract_text=contract_text)
        except Exception as exc:
            finding_idx += 1
            log("Step 2: Analyze", f"Clause {clause.number} analysis error -> HUMAN_REVIEW ({exc})")
            log("Clause Done", f"Clause {clause.number}: failed")
            findings.append(
                Finding(
                    finding_id=f"F{finding_idx}",
                    clause_number=clause.number,
                    clause_title=clause.title,
                    clause_text=clause.text,
                    rule_id="ERROR",
                    rule_title="Analysis Error",
                    exact_quote="",
                    quote_verified=False,
                    decision="HUMAN_REVIEW",
                    severity="escalate",
                    reason=f"Analysis failed ({exc}); routed to human review.",
                    error=str(exc),
                )
            )
            continue

        for fact in facts:
            finding_idx += 1
            fid = f"F{finding_idx}"

            # Step 3: Check (deterministic Python)
            check = check_fact_against_rule(fact, clause.text)
            log(
                "Step 3: Check",
                f"Clause {clause.number} / {check.rule_id}: {check.status} "
                f"(quote_verified={check.quote_verified})",
            )

            orig_excerpt = fact.exact_quote or clause.text
            proposed = ""
            ver_passed: bool | None = None
            ver_notes = ""
            retries = 0
            has_error = False

            # Step 4 & 5: Redline & Verify (only when deviation needs a redline)
            if check.needs_redline:
                feedback = ""
                for attempt in range(2):  # initial attempt + 1 retry
                    try:
                        log(
                            "Step 4: Redline",
                            f"Proposing redline for Clause {clause.number} ({check.rule_id})"
                            + (" [retry]" if attempt == 1 else "..."),
                        )
                        orig_excerpt, proposed = propose_redline(
                            clause=clause,
                            check=check,
                            exact_quote=fact.exact_quote,
                            gemini=gemini,
                            verifier_feedback=feedback,
                        )
                        resulting_clause, applied = apply_redline_to_clause(
                            clause.text, orig_excerpt, proposed
                        )
                        if not applied:
                            ver_passed = False
                            ver_notes = (
                                "Could not locate original_excerpt verbatim in clause to apply redline."
                            )
                            log(
                                "Step 5: Verify",
                                f"Clause {clause.number} ({check.rule_id}) apply failed -> {ver_notes}",
                            )
                        else:
                            log(
                                "Step 5: Verify",
                                f"Verifying resulting clause for Clause {clause.number} ({check.rule_id})...",
                            )
                            ver_passed, ver_notes = verify_redline(
                                clause=clause,
                                check=check,
                                original_excerpt=orig_excerpt,
                                proposed_redline=proposed,
                                gemini=gemini,
                                resulting_clause=resulting_clause,
                            )
                        if ver_passed:
                            break
                        feedback = ver_notes
                        if attempt == 0:
                            retries = 1
                    except GeminiError as exc:
                        has_error = True
                        ver_passed = False
                        ver_notes = f"API/parse error during redline/verify: {exc}"
                        log("Step 5: Verify", f"Clause {clause.number} error -> HUMAN_REVIEW ({exc})")
                        break

            decision = assign_decision(
                check=check,
                verification_passed=ver_passed,
                has_error=has_error,
            )

            f_obj = Finding(
                finding_id=fid,
                clause_number=clause.number,
                clause_title=clause.title,
                clause_text=clause.text,
                rule_id=check.rule_id,
                rule_title=check.rule_title,
                exact_quote=fact.exact_quote,
                quote_verified=check.quote_verified,
                decision=decision,
                severity=check.severity,
                reason=check.reason,
                original_excerpt=orig_excerpt,
                proposed_redline=proposed,
                verification_passed=ver_passed,
                verification_notes=ver_notes,
                retry_count=retries,
                error=ver_notes if has_error else "",
            )
            findings.append(f_obj)
            clause_findings.append(f_obj)

        if any(cf.error for cf in clause_findings):
            clause_outcome = "failed"
        elif any(cf.decision == "HUMAN_REVIEW" for cf in clause_findings):
            clause_outcome = "needs your review"
        elif any(cf.decision == "AUTO_SUGGEST" for cf in clause_findings):
            clause_outcome = "fixes suggested"
        elif any(cf.decision == "COMPLIANT" for cf in clause_findings):
            clause_outcome = "compliant"
        else:
            clause_outcome = "no rule"
        log("Clause Done", f"Clause {clause.number}: {clause_outcome}")

    result.findings = findings
    result.api_calls = gemini.api_calls
    log("Done", f"Completed {len(findings)} finding(s) using {gemini.api_calls} Gemini API call(s).")
    return result
