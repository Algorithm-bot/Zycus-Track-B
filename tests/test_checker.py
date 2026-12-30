"""Unit tests for deterministic Python checks, boundaries, traps, and segmentation."""

from __future__ import annotations

import unittest

from src.checker import assign_decision, check_fact_against_rule, verify_quote_in_clause
from src.input_validator import validate_contract_input
from src.models import ExtractedFact
from src.pipeline import run_pipeline
from src.redliner import apply_redline_to_clause
from src.segmenter import segment_contract
from src.verifier import filter_false_removed_terms


class TestSegmenter(unittest.TestCase):
    def test_segments_standard_clauses_and_preamble(self) -> None:
        text = (
            "MASTER SERVICES AGREEMENT\n"
            "Between Alpha and Zycus.\n\n"
            "1. Term. Initial term 12 months.\n"
            "2. Payment. Net 30 days.\n"
            "3. Confidentiality. Keep secret."
        )
        preamble, clauses = segment_contract(text)
        self.assertIn("MASTER SERVICES AGREEMENT", preamble)
        self.assertEqual(len(clauses), 3)
        self.assertEqual([c.number for c in clauses], ["1", "2", "3"])
        self.assertEqual(clauses[1].title, "Payment")


class TestQuoteVerification(unittest.TestCase):
    def test_quote_verified_with_whitespace_normalization(self) -> None:
        clause = "Either party may terminate\nfor convenience upon 7 days' written notice."
        self.assertTrue(verify_quote_in_clause("terminate for convenience upon 7 days' written notice.", clause))
        self.assertFalse(verify_quote_in_clause("terminate upon 30 days' notice", clause))


class TestBoundaryChecks(unittest.TestCase):
    def test_termination_notice_boundaries_29_30_31(self) -> None:
        clause = "Either party may terminate for convenience upon X days' written notice."
        for days, expected_status, expected_decision in [
            (29, "DEVIATION", "AUTO_SUGGEST"),
            (30, "COMPLIANT", "COMPLIANT"),
            (31, "COMPLIANT", "COMPLIANT"),
        ]:
            fact = ExtractedFact(
                rule_id="R2_TERMINATION_CONVENIENCE",
                exact_quote=clause,
                termination_notice_days=days,
            )
            chk = check_fact_against_rule(fact, clause)
            self.assertEqual(chk.status, expected_status, f"Failed for {days} days")
            ver = True if chk.needs_redline else None
            self.assertEqual(assign_decision(chk, verification_passed=ver), expected_decision)

    def test_auto_renewal_boundaries_29_30_31(self) -> None:
        clause = "Automatically renewing unless notice is given X days prior without penalty."
        for days, expected_status in [(29, "DEVIATION"), (30, "COMPLIANT"), (31, "COMPLIANT")]:
            fact = ExtractedFact(
                rule_id="R3_AUTO_RENEWAL",
                exact_quote=clause,
                renewal_notice_days=days,
                cancellable_without_penalty=True,
            )
            chk = check_fact_against_rule(fact, clause)
            self.assertEqual(chk.status, expected_status, f"Failed for {days} days")

    def test_payment_terms_boundaries_29_30_31(self) -> None:
        clause = "Customer shall pay all invoiced amounts within X days of receipt."
        for days, expected_status in [(29, "DEVIATION"), (30, "COMPLIANT"), (31, "COMPLIANT")]:
            fact = ExtractedFact(
                rule_id="R6_PAYMENT_TERMS",
                exact_quote=clause,
                payment_net_days=days,
            )
            chk = check_fact_against_rule(fact, clause)
            self.assertEqual(chk.status, expected_status, f"Failed for Net {days}")
            self.assertEqual(chk.severity, "escalate")

    def test_liability_cap_boundaries_11_12_13(self) -> None:
        clause = "Vendor's total liability shall not exceed the fees paid in the preceding N months."
        # 11 months (< 12): known trap -> HUMAN_REVIEW
        f11 = ExtractedFact(rule_id="R1_LIABILITY_CAP", exact_quote=clause, liability_cap_months=11)
        c11 = check_fact_against_rule(f11, clause)
        self.assertTrue(c11.force_human_review)
        self.assertEqual(assign_decision(c11, verification_passed=True), "HUMAN_REVIEW")

        # 12 months (== 12): COMPLIANT
        f12 = ExtractedFact(rule_id="R1_LIABILITY_CAP", exact_quote=clause, liability_cap_months=12)
        c12 = check_fact_against_rule(f12, clause)
        self.assertEqual(c12.status, "COMPLIANT")
        self.assertEqual(assign_decision(c12), "COMPLIANT")

        # 13 months (> 12): DEVIATION -> AUTO_SUGGEST when verified
        f13 = ExtractedFact(rule_id="R1_LIABILITY_CAP", exact_quote=clause, liability_cap_months=13)
        c13 = check_fact_against_rule(f13, clause)
        self.assertEqual(c13.status, "DEVIATION")
        self.assertFalse(c13.force_human_review)
        self.assertEqual(assign_decision(c13, verification_passed=True), "AUTO_SUGGEST")


class TestTrapsAndDecisions(unittest.TestCase):
    def test_governing_law_vendor_routes_to_human_review(self) -> None:
        clause = "Governed by the laws of Vendor's headquarters."
        fact = ExtractedFact(
            rule_id="R7_GOVERNING_LAW",
            exact_quote=clause,
            jurisdiction_type="vendor",
            jurisdiction_text="Vendor's headquarters",
        )
        chk = check_fact_against_rule(fact, clause)
        self.assertTrue(chk.force_human_review)
        self.assertTrue(chk.needs_redline)
        self.assertIn("Vendor", chk.reason)
        self.assertEqual(assign_decision(chk, verification_passed=True), "HUMAN_REVIEW")

    def test_governing_law_named_jurisdiction_human_review_without_redline(self) -> None:
        clause = "This Agreement is governed by the laws of the State of Delaware."
        fact = ExtractedFact(
            rule_id="R7_GOVERNING_LAW",
            exact_quote=clause,
            jurisdiction_type="named",
            jurisdiction_text="the State of Delaware",
        )
        chk = check_fact_against_rule(fact, clause)
        self.assertTrue(chk.force_human_review)
        self.assertFalse(chk.needs_redline)
        self.assertIn("Delaware", chk.reason)
        self.assertNotIn("Vendor", chk.reason)
        self.assertEqual(assign_decision(chk), "HUMAN_REVIEW")

    def test_auto_renewal_reason_lists_both_short_notice_and_penalty(self) -> None:
        clause = "Renews automatically unless 15 days notice is given, subject to a 10% cancellation fee."
        fact = ExtractedFact(
            rule_id="R3_AUTO_RENEWAL",
            exact_quote=clause,
            renewal_notice_days=15,
            cancellable_without_penalty=False,
        )
        chk = check_fact_against_rule(fact, clause)
        self.assertEqual(chk.status, "DEVIATION")
        self.assertIn("15 days", chk.reason)
        self.assertIn("penalty", chk.reason)

    def test_data_ownership_reason_lists_both_ownership_and_broad_use(self) -> None:
        clause = "All data is owned by Vendor. Vendor may use data to improve its services."
        fact = ExtractedFact(
            rule_id="R4_DATA_OWNERSHIP",
            exact_quote=clause,
            data_owner="vendor",
            vendor_broad_use=True,
        )
        chk = check_fact_against_rule(fact, clause)
        self.assertEqual(chk.status, "DEVIATION")
        self.assertIn("vendor", chk.reason.lower())
        self.assertIn("use", chk.reason.lower())

    def test_one_sided_indemnification_routes_to_human_review(self) -> None:
        clause = "Customer shall indemnify Vendor. Vendor shall have no indemnification obligations."
        fact = ExtractedFact(
            rule_id="R5_INDEMNIFICATION",
            exact_quote=clause,
            is_mutual=False,
        )
        chk = check_fact_against_rule(fact, clause)
        self.assertTrue(chk.force_human_review)
        self.assertTrue(chk.needs_redline)
        self.assertEqual(assign_decision(chk, verification_passed=True), "HUMAN_REVIEW")

    def test_hallucinated_quote_forces_human_review(self) -> None:
        clause = "Customer shall pay within 15 days."
        fact = ExtractedFact(
            rule_id="R6_PAYMENT_TERMS",
            exact_quote="This quote does not exist in the clause.",
            payment_net_days=15,
        )
        chk = check_fact_against_rule(fact, clause)
        self.assertFalse(chk.quote_verified)
        self.assertEqual(assign_decision(chk, verification_passed=True), "HUMAN_REVIEW")

    def test_failed_verification_forces_human_review(self) -> None:
        clause = "Customer shall pay within 15 days."
        fact = ExtractedFact(
            rule_id="R6_PAYMENT_TERMS",
            exact_quote=clause,
            payment_net_days=15,
        )
        chk = check_fact_against_rule(fact, clause)
        self.assertEqual(assign_decision(chk, verification_passed=False), "HUMAN_REVIEW")

    def test_no_rule_never_marked_compliant(self) -> None:
        clause = "Each party agrees to maintain confidentiality using reasonable care."
        fact = ExtractedFact(
            rule_id="NO_RULE",
            exact_quote=clause,
            unrule_risk_note="No survival period specified.",
        )
        chk = check_fact_against_rule(fact, clause)
        self.assertEqual(assign_decision(chk), "NO_RULE")
        self.assertIn("survival period", chk.reason)

    def test_one_rule_finding_covers_related_data_and_use_while_unrelated_gets_no_rule(self) -> None:
        data_clause = (
            "5. Data. All data and derivative works generated on the platform belong to Provider, "
            "and Provider may use such data to improve its products."
        )
        data_fact = ExtractedFact(
            rule_id="R4_DATA_OWNERSHIP",
            exact_quote="All data and derivative works generated on the platform belong to Provider, and Provider may use such data to improve its products.",
            data_owner="vendor",
            vendor_broad_use=True,
        )
        chk_data = check_fact_against_rule(data_fact, data_clause)
        self.assertTrue(chk_data.quote_verified)
        self.assertEqual(chk_data.status, "DEVIATION")

        pay_clause = "2. Payment. Fees are due within 15 days. Late amounts accrue 2% interest monthly."
        pay_fact = ExtractedFact(
            rule_id="R6_PAYMENT_TERMS",
            exact_quote="Fees are due within 15 days.",
            payment_net_days=15,
        )
        interest_fact = ExtractedFact(
            rule_id="NO_RULE",
            exact_quote="Late amounts accrue 2% interest monthly.",
            unrule_risk_note="High late interest rate.",
        )
        self.assertEqual(check_fact_against_rule(pay_fact, pay_clause).status, "DEVIATION")
        self.assertEqual(check_fact_against_rule(interest_fact, pay_clause).status, "NO_RULE")


class TestRedlineApplicationAndVerifierHelpers(unittest.TestCase):
    def test_apply_redline_to_clause_replaces_excerpt_and_detects_missing(self) -> None:
        clause = "2. Payment. Customer shall pay within 15 days. Late fees accrue at 2%."
        resulting, ok = apply_redline_to_clause(clause, "within 15 days", "within 30 days")
        self.assertTrue(ok)
        self.assertEqual(resulting, "2. Payment. Customer shall pay within 30 days. Late fees accrue at 2%.")

        _, missing_ok = apply_redline_to_clause(clause, "nonexistent phrase", "replacement")
        self.assertFalse(missing_ok)

    def test_filter_false_removed_terms_drops_terms_present_in_resulting_clause(self) -> None:
        resulting = "All data, insights, and derivative works shall remain the property of Customer."
        remaining = filter_false_removed_terms(["derivative works", "audit rights"], resulting)
        self.assertEqual(remaining, ["audit rights"])


class TestInputValidator(unittest.TestCase):
    def test_not_a_contract_stops_with_no_findings(self) -> None:
        res_val = validate_contract_input("Mix flour, sugar, and eggs. Bake at 350 degrees for 25 minutes.")
        self.assertFalse(res_val.valid)
        self.assertEqual(res_val.error_code, "NOT_A_CONTRACT")
        self.assertEqual(res_val.message, "No contract clauses found")

        pipe_res = run_pipeline("Just a random grocery list: apples, milk, bread.")
        self.assertEqual(pipe_res.validation_error, "No contract clauses found")
        self.assertEqual(pipe_res.findings, [])
        self.assertEqual(pipe_res.api_calls, 0)

    def test_multiple_agreements_repeated_titles(self) -> None:
        text = (
            "MASTER SERVICES AGREEMENT\n1. Payment. Net 30.\n\n"
            "NON-DISCLOSURE AGREEMENT\n1. Confidentiality. Keep secret."
        )
        res = validate_contract_input(text)
        self.assertFalse(res.valid)
        self.assertEqual(res.error_code, "MULTIPLE_CONTRACTS")

    def test_multiple_agreements_repeated_party_definitions(self) -> None:
        text = (
            "This Agreement is entered into between Alpha and Beta. Customer shall pay.\n\n"
            "This Agreement is entered into between Gamma and Delta. Vendor shall deliver."
        )
        res = validate_contract_input(text)
        self.assertFalse(res.valid)
        self.assertEqual(res.error_code, "MULTIPLE_CONTRACTS")

    def test_multiple_agreements_clause_numbers_restarting(self) -> None:
        text = (
            "1. Term. 12 months.\n"
            "2. Payment. Customer shall pay within 30 days.\n"
            "1. Scope. Vendor shall provide services.\n"
            "2. Liability. Capped at 12 months."
        )
        res = validate_contract_input(text)
        self.assertFalse(res.valid)
        self.assertEqual(res.error_code, "MULTIPLE_CONTRACTS")

    def test_contract_with_typos_and_no_numbered_clauses_still_works(self) -> None:
        typo_contract = (
            "1. Paymnt Terms. Customr shall pay all invoicd amounts within 15 days.\n"
            "2. Liabilty. Vndor liability shall not exced 12 months of fees."
        )
        self.assertTrue(validate_contract_input(typo_contract).valid)

        unnumbered_contract = (
            "Customer shall pay all invoiced amounts within 30 days of receipt.\n\n"
            "Either party may terminate for convenience upon 30 days' written notice."
        )
        self.assertTrue(validate_contract_input(unnumbered_contract).valid)
        _, clauses = segment_contract(unnumbered_contract)
        self.assertEqual(len(clauses), 2)

    def test_pasted_snippet_without_title_still_works(self) -> None:
        snippet = (
            "3. Limitation of Liability. Vendor's total liability shall not exceed 6 months of fees.\n"
            "4. Payment. Customer shall pay within 15 days."
        )
        self.assertTrue(validate_contract_input(snippet).valid)


if __name__ == "__main__":
    unittest.main()
