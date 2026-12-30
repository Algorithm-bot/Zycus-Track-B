"""Tests for PDF extraction (multi-page, scanned, encrypted, corrupt) and PDF report generation."""

from __future__ import annotations

import io
import unittest

from pypdf import PdfReader, PdfWriter
from reportlab.pdfgen import canvas

from src.models import Clause, Finding, PipelineResult
from src.report import PDFExtractionError, build_pdf_report, extract_text_from_pdf_bytes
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
        self.assertIn("Zycus Contract Redlining Report", extracted)
        self.assertIn("₹50,000", extracted)
        self.assertIn("Vendor’s", extracted)
        self.assertIn("ACCEPTED", extracted)
        self.assertIn("FAILED", extracted)


if __name__ == "__main__":
    unittest.main()
