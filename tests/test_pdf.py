"""Tests for PDF extraction (multi-page, scanned, encrypted, corrupt) and PDF report generation."""

from __future__ import annotations

import io
import unittest

from dataclasses import replace
from datetime import date

from pypdf import PdfReader, PdfWriter
from reportlab.pdfgen import canvas

from src.models import Clause, Finding, PipelineResult
from src.report import (
    PDFExtractionError,
    build_clean_contract_parts,
    build_clean_contract_pdf,
    build_pdf_report,
    build_report_filenames,
    extract_text_from_pdf_bytes,
    get_clean_contract_blockers,
)
from src.segmenter import segment_contract


def _make_multipage_pdf() -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf)

    # Page 1
    c.drawString(72, 770, "CONFIDENTIAL VENDOR DRAFT")
    c.drawString(72, 730, "VENDOR SERVICES AGREEMENT")
    c.drawString(72, 700, "1. Term and Termination. Either party may terminate")
    c.drawString(72, 682, "for convenience upon 7 days' written notice.")
    c.drawString(72, 40, "Page 1 of 3")
    c.showPage()

    # Page 2
    c.drawString(72, 770, "CONFIDENTIAL VENDOR DRAFT")
    c.drawString(72, 730, "2. Fees and Payment. Customer shall pay all invoiced")
    c.drawString(72, 712, "amounts within 15 days of receipt.")
    c.drawString(72, 40, "Page 2 of 3")
    c.showPage()

    # Page 3
    c.drawString(72, 770, "CONFIDENTIAL VENDOR DRAFT")
    c.drawString(72, 730, "3. Governing Law. Governed by the laws of Delaware.")
    c.drawString(72, 40, "Page 3 of 3")
    c.showPage()

    c.save()
    return buf.getvalue()


def _make_blank_pdf() -> bytes:
    buf = io.BytesIO()
    c = canvas.Canvas(buf)
    c.showPage()
    c.save()
    return buf.getvalue()


def _make_encrypted_pdf() -> bytes:
    raw = _make_multipage_pdf()
    reader = PdfReader(io.BytesIO(raw))
    writer = PdfWriter()
    for p in reader.pages:
        writer.add_page(p)
    writer.encrypt("secret123")
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


class TestPDFExtraction(unittest.TestCase):
    def test_multipage_pdf_strips_headers_footers_and_unwraps_clauses(self) -> None:
        pdf_bytes = _make_multipage_pdf()
        text = extract_text_from_pdf_bytes(pdf_bytes)
        self.assertNotIn("CONFIDENTIAL VENDOR DRAFT", text)
        self.assertNotIn("Page 1 of 3", text)
        self.assertNotIn("Page 2 of 3", text)
        self.assertIn("terminate for convenience upon 7 days' written notice.", text)

        preamble, clauses = segment_contract(text)
        self.assertIn("VENDOR SERVICES AGREEMENT", preamble)
        self.assertEqual(len(clauses), 3)
        self.assertEqual([c.number for c in clauses], ["1", "2", "3"])

    def test_scanned_blank_pdf_raises_clear_error(self) -> None:
        with self.assertRaises(PDFExtractionError) as ctx:
            extract_text_from_pdf_bytes(_make_blank_pdf())
        self.assertIn("scanned", str(ctx.exception).lower())

    def test_encrypted_pdf_raises_clear_error(self) -> None:
        with self.assertRaises(PDFExtractionError) as ctx:
            extract_text_from_pdf_bytes(_make_encrypted_pdf())
        self.assertIn("encrypted", str(ctx.exception).lower())

    def test_corrupt_pdf_raises_clear_error(self) -> None:
        with self.assertRaises(PDFExtractionError) as ctx:
            extract_text_from_pdf_bytes(b"not-a-pdf-at-all")
        self.assertIn("corrupt", str(ctx.exception).lower())


class TestPDFReport(unittest.TestCase):
    def test_build_pdf_report_handles_unicode_wrapping_and_flags(self) -> None:
        result = PipelineResult(
            model_name="gemini-3.5-flash-lite",
            preamble="AGREEMENT",
            clauses=[
                Clause("clause_1", "1", "Payment", "1. Payment. Customer shall pay ₹50,000 within 15 days."),
                Clause("clause_2", "2", "Indemnity", "2. Indemnity. Customer indemnifies Vendor’s losses."),
            ],
            findings=[
                Finding(
                    finding_id="F1",
                    clause_number="1",
                    clause_title="Payment",
                    clause_text="1. Payment. Customer shall pay ₹50,000 within 15 days.",
                    rule_id="R6_PAYMENT_TERMS",
                    rule_title="Payment Terms",
                    exact_quote="Customer shall pay ₹50,000 within 15 days.",
                    quote_verified=True,
                    decision="AUTO_SUGGEST",
                    severity="escalate",
                    reason="Payment terms are Net 15, shorter than the Net 30 minimum.",
                    original_excerpt="Customer shall pay ₹50,000 within 15 days.",
                    proposed_redline="Customer shall pay ₹50,000 within 30 days.",
                    verification_passed=True,
                    verification_notes="Passed cleanly.",
                    user_action="accepted",
                ),
                Finding(
                    finding_id="F2",
                    clause_number="2",
                    clause_title="Indemnity",
                    clause_text="2. Indemnity. Customer indemnifies Vendor’s losses.",
                    rule_id="R5_INDEMNIFICATION",
                    rule_title="Mutual Indemnification",
                    exact_quote="Customer indemnifies Vendor’s losses.",
                    quote_verified=True,
                    decision="HUMAN_REVIEW",
                    severity="escalate",
                    reason="Indemnification is one-sided in Vendor’s favor rather than mutual. " + ("Very long explanation text. " * 12),
                    original_excerpt="Customer indemnifies Vendor’s losses.",
                    proposed_redline="Each party indemnifies the other for its own breach.",
                    verification_passed=False,
                    verification_notes="Failed verification after retry.",
                    retry_count=1,
                    user_action="pending",
                ),
            ],
            api_calls=6,
        )

        pdf_bytes = build_pdf_report(result)
        reader = PdfReader(io.BytesIO(pdf_bytes))
        self.assertGreaterEqual(len(reader.pages), 1)
        extracted = "\n".join(p.extract_text() or "" for p in reader.pages)
        self.assertIn("INTERNAL REVIEW REPORT", extracted)
        self.assertIn("₹50,000", extracted)
        self.assertIn("Vendor’s", extracted)
        self.assertIn("ACCEPTED", extracted)
        self.assertIn("FAILED", extracted)


class TestCleanContractToSend(unittest.TestCase):
    def _sample_result(self) -> PipelineResult:
        return PipelineResult(
            model_name="gemini-3.5-flash-lite",
            preamble=(
                "VENDOR SERVICES AGREEMENT\n"
                'This Agreement is entered into between Northwind Solutions/Pvt. Ltd. ("Vendor") and Zycus Inc. ("Customer").'
            ),
            clauses=[
                Clause(
                    "clause_1",
                    "1",
                    "Payment",
                    "1. Payment. Customer shall pay within 15 days of receipt. Late fees accrue at 2% per month.",
                ),
                Clause(
                    "clause_2",
                    "2",
                    "Indemnification",
                    "2. Indemnification. Customer shall indemnify Vendor. Vendor has no obligations.",
                ),
                Clause(
                    "clause_3",
                    "3",
                    "Governing Law",
                    "3. Governing Law. Governed by the laws of Vendor's headquarters.",
                ),
            ],
            findings=[
                Finding(
                    finding_id="F1",
                    clause_number="1",
                    clause_title="Payment",
                    clause_text="1. Payment. Customer shall pay within 15 days of receipt. Late fees accrue at 2% per month.",
                    rule_id="R6_PAYMENT_TERMS",
                    rule_title="Payment Terms",
                    exact_quote="within 15 days of receipt",
                    quote_verified=True,
                    decision="AUTO_SUGGEST",
                    severity="escalate",
                    reason="Net 15 is shorter than Net 30.",
                    original_excerpt="within 15 days of receipt",
                    proposed_redline="within 30 days of receipt",
                    verification_passed=True,
                    user_action="accepted",
                ),
                Finding(
                    finding_id="F2",
                    clause_number="2",
                    clause_title="Indemnification",
                    clause_text="2. Indemnification. Customer shall indemnify Vendor. Vendor has no obligations.",
                    rule_id="R5_INDEMNIFICATION",
                    rule_title="Mutual Indemnification",
                    exact_quote="Customer shall indemnify Vendor. Vendor has no obligations.",
                    quote_verified=True,
                    decision="HUMAN_REVIEW",
                    severity="escalate",
                    reason="One-sided indemnity.",
                    original_excerpt="Customer shall indemnify Vendor. Vendor has no obligations.",
                    proposed_redline="Each party shall indemnify the other for its own breach.",
                    verification_passed=True,
                    user_action="rejected",
                ),
                Finding(
                    finding_id="F3",
                    clause_number="3",
                    clause_title="Governing Law",
                    clause_text="3. Governing Law. Governed by the laws of Vendor's headquarters.",
                    rule_id="R7_GOVERNING_LAW",
                    rule_title="Governing Law & Jurisdiction",
                    exact_quote="Vendor's headquarters",
                    quote_verified=True,
                    decision="HUMAN_REVIEW",
                    severity="negotiate",
                    reason="Tied to Vendor.",
                    original_excerpt="Vendor's headquarters",
                    proposed_redline="[CHOOSE_JURISDICTION]",
                    verification_passed=True,
                    user_action="accepted",
                ),
            ],
            api_calls=9,
        )

    def test_filenames_sanitize_unsafe_characters(self) -> None:
        res = self._sample_result()
        internal_name, clean_name = build_report_filenames(res, today=date(2026, 12, 30))
        self.assertEqual(internal_name, "INTERNAL_Review_Northwind_Solutions_Pvt_Ltd_2026-12-30.pdf")
        self.assertEqual(clean_name, "Northwind_Solutions_Pvt_Ltd_VENDOR_SERVICES_AGREEMENT_2026-12-30.pdf")

    def test_blockers_catch_pending_items_and_placeholder(self) -> None:
        res = self._sample_result()
        # Placeholder remains when jurisdiction_choice is empty
        blockers = get_clean_contract_blockers(res, jurisdiction_choice="")
        self.assertEqual(len(blockers), 1)
        self.assertIn("[CHOOSE_JURISDICTION]", blockers[0])

        # Pending item blocks download
        res.findings[0].user_action = "pending"
        blockers2 = get_clean_contract_blockers(res, jurisdiction_choice="the State of Delaware")
        self.assertEqual(len(blockers2), 1)
        self.assertIn("Clause 1", blockers2[0])

    def test_partial_clause_redline_rejected_and_edited_text(self) -> None:
        res = self._sample_result()
        # F1 accepted (partial clause replacement), F2 rejected (keeps original), F3 edited
        res.findings[2].user_action = "edited"
        res.findings[2].edited_redline = "the State of New York"

        self.assertEqual(get_clean_contract_blockers(res), [])
        preamble, clauses = build_clean_contract_parts(res)

        # Partial replacement preserved surrounding sentence in Clause 1
        self.assertIn("within 30 days of receipt.", clauses[0])
        self.assertIn("Late fees accrue at 2% per month.", clauses[0])

        # Rejected F2 kept original wording
        self.assertIn("Customer shall indemnify Vendor. Vendor has no obligations.", clauses[1])

        # Edited F3 used edited text
        self.assertIn("the State of New York", clauses[2])

    def test_pending_review_without_proposal_and_non_jurisdiction_placeholder(self):
        res = self._sample_result()
        res.preamble += "\nEffective date [INSERT_DATE]"
        res.findings[1].user_action = "pending"
        res.findings[1].proposed_redline = ""
        issues = get_clean_contract_blockers(res, "Delaware")
        self.assertEqual(len(issues), 2)
        self.assertIn("F2", issues[0])
        self.assertIn("[INSERT_DATE]", issues[1])
        with self.assertRaises(ValueError):
            build_clean_contract_pdf(res, "Delaware")

    def test_unmatched_ambiguous_and_overlapping_redlines_cannot_replace_clause(self):
        for excerpt in ("not in source", "a", "15 days"):
            with self.subTest(excerpt=excerpt):
                res = self._sample_result()
                res.findings.append(replace(res.findings[0], finding_id="F4",
                                            original_excerpt=excerpt, proposed_redline="X"))
                with self.assertRaisesRegex(ValueError, "F4"):
                    build_clean_contract_pdf(res, "Delaware")
                self.assertIn("Late fees accrue", build_clean_contract_parts(res)[1][0])

    def test_edits_use_original_positions_and_strip_markdown(self):
        res = self._sample_result()
        res.preamble = "# " + res.preamble
        res.findings[0].proposed_redline = "within **30 days** of receipt at 2%"
        res.findings.append(replace(res.findings[0], finding_id="F4", original_excerpt="2%",
                                    user_action="edited", edited_redline="1%"))
        preamble, clauses = build_clean_contract_parts(res, "Delaware")
        self.assertTrue(preamble.startswith("VENDOR SERVICES AGREEMENT"))
        self.assertEqual(clauses[0], "1. Payment. Customer shall pay within 30 days of receipt at 2%. Late fees accrue at 1% per month.")
        pdf = PdfReader(io.BytesIO(build_clean_contract_pdf(res, "Delaware")))
        self.assertNotIn("**", pdf.pages[0].extract_text())

    def test_whole_clause_edit_keeps_number_and_heading(self):
        res = self._sample_result()
        res.findings[0].original_excerpt = res.clauses[0].text
        res.findings[0].proposed_redline = "Payment is due at delivery."
        self.assertEqual(build_clean_contract_parts(res)[1][0],
                         "1. Payment. Payment is due at delivery.")

    def test_original_jurisdiction_and_rejected_choice(self):
        res = self._sample_result()
        res.findings[2].user_action = "rejected"
        self.assertFalse(get_clean_contract_blockers(res))
        res.preamble += "\nCourts of [CHOOSE_JURISDICTION]"
        self.assertTrue(get_clean_contract_blockers(res))
        self.assertIn("Courts of Delaware", build_clean_contract_parts(res, "Delaware")[0])
        self.assertFalse(get_clean_contract_blockers(res, "Delaware"))

    def test_customer_first_and_unnumbered_title(self):
        res = self._sample_result()
        res.preamble = ""
        res.clauses[:0] = [
            Clause("title", "a", "", "# Support / Agreement"),
            Clause("parties", "b", "", 'Between Buyer ("Customer") and A&B Ltd. (“Provider”)'),
        ]
        self.assertEqual(build_report_filenames(res, date(2026, 12, 30))[1],
                         "A_B_Ltd_Support_Agreement_2026-12-30.pdf")

    def test_partial_change_in_sentence_without_heading(self):
        res = self._sample_result()
        res.clauses[0].text = "1. Customer shall pay within 15 days of receipt. Other terms apply."
        self.assertEqual(build_clean_contract_parts(res)[1][0],
                         "1. Customer shall pay within 30 days of receipt. Other terms apply.")
        self.assertFalse(get_clean_contract_blockers(res, "Delaware"))

    def test_review_annotations_in_replacement_block_export(self):
        res = self._sample_result()
        for wording in ("~~15 days~~ 30 days", "30 days\n**Severity:** high", "Zycus review"):
            res.findings[0].proposed_redline = wording
            with self.assertRaisesRegex(ValueError, "review notes"):
                build_clean_contract_pdf(res, "Delaware")

    def test_all_accepted_clean_pdf_has_no_internal_text_or_metadata(self) -> None:
        res = self._sample_result()
        res.findings[1].user_action = "accepted"
        pdf_bytes = build_clean_contract_pdf(res, jurisdiction_choice="the State of Delaware")
        reader = PdfReader(io.BytesIO(pdf_bytes))
        extracted = "\n".join(p.extract_text() or "" for p in reader.pages)

        self.assertIn("VENDOR SERVICES AGREEMENT", extracted)
        self.assertIn("within 30 days of receipt", extracted)
        self.assertIn("Each party shall indemnify the other for its own breach.", extracted)
        self.assertIn("the State of Delaware", extracted)
        self.assertIn("Page 1", extracted)

        # No internal review wording or metadata
        lower_text = extracted.lower()
        for forbidden in ("gemini", "human_review", "auto_suggest", "playbook", "zycus review", "severity"):
            self.assertNotIn(forbidden, lower_text)
        meta = reader.metadata or {}
        for forbidden in ("gemini", "playbook", "zycus review", "severity", "findings"):
            self.assertNotIn(forbidden, str(meta).lower())
        self.assertEqual(meta.get("/Author", ""), "")
        self.assertEqual(meta.get("/Subject", ""), "")
        self.assertEqual(meta.get("/Creator", ""), "")


if __name__ == "__main__":
    unittest.main()
