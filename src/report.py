"""Report generation (Markdown, JSON, PDF) and document text extraction (.docx, .pdf)."""

from __future__ import annotations

import io
import json
import re
import zipfile
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import asdict
from pathlib import Path
from xml.sax.saxutils import escape

from pypdf import PdfReader
from reportlab.lib import colors
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from src.models import PipelineResult


class PDFExtractionError(ValueError):
    """Raised when an uploaded PDF is encrypted, scanned (no text), or corrupt."""


_PAGE_NUM_LINE_RE = re.compile(
    r"^\s*(?:page\s+\d+(?:\s+of\s+\d+)?|[-–—]?\s*\d+\s*[-–—]?|\d+\s*/\s*\d+)\s*$",
    re.IGNORECASE,
)
_CLAUSE_LINE_START_RE = re.compile(
    r"^\s*(?:(?:Section|Article|Clause)\s+)?\d+(?:\.\d+)*[.)]\s+",
    re.IGNORECASE,
)


def _normalize_header_footer(line: str) -> str:
    """Normalize digits in a candidate header/footer line so 'Page 1' and 'Page 2' match."""
    return re.sub(r"\d+", "#", line.strip()).lower()


def _clean_pdf_pages(raw_pages: list[str]) -> str:
    """Strip repeating page headers/footers, page numbers, and broken line wraps."""
    split_pages: list[list[str]] = []
    first_lines: Counter[str] = Counter()
    last_lines: Counter[str] = Counter()

    for page_text in raw_pages:
        lines = [ln.strip() for ln in page_text.replace("\r\n", "\n").split("\n") if ln.strip()]
        split_pages.append(lines)
        if len(raw_pages) >= 2 and lines:
            first_lines[_normalize_header_footer(lines[0])] += 1
            if len(lines) > 1:
                last_lines[_normalize_header_footer(lines[-1])] += 1

    repeated_headers = {k for k, cnt in first_lines.items() if cnt >= 2}
    repeated_footers = {k for k, cnt in last_lines.items() if cnt >= 2}

    cleaned_lines: list[str] = []
    for lines in split_pages:
        if not lines:
            continue
        filtered: list[str] = []
        for idx, ln in enumerate(lines):
            norm = _normalize_header_footer(ln)
            if idx == 0 and norm in repeated_headers:
                continue
            if idx == len(lines) - 1 and norm in repeated_footers:
                continue
            if (idx == 0 or idx == len(lines) - 1) and _PAGE_NUM_LINE_RE.match(ln):
                continue
            filtered.append(ln)
        cleaned_lines.extend(filtered)

    # Rejoin broken line wraps while preserving headings and numbered clause boundaries
    paragraphs: list[str] = []
    buf = ""
    for ln in cleaned_lines:
        is_new_clause = bool(_CLAUSE_LINE_START_RE.match(ln))
        is_heading = ln.isupper() and len(ln.split()) <= 8

        if not buf:
            buf = ln
            continue

        if is_new_clause or is_heading or (buf.isupper() and len(buf.split()) <= 8):
            paragraphs.append(buf)
            buf = ln
            continue

        # De-hyphenate soft line-end hyphenation (e.g. "indemni-\nfication")
        if buf.endswith("-") and ln and ln[0].islower():
            buf = buf[:-1] + ln
        else:
            buf = f"{buf} {ln}"

    if buf:
        paragraphs.append(buf)

    return "\n\n".join(paragraphs).strip()


def extract_text_from_pdf_bytes(data: bytes) -> str:
    """Extract and clean text from a PDF, rejecting encrypted, scanned, or corrupt files."""
    if not data:
        raise PDFExtractionError("Uploaded PDF file is empty.")

    try:
        reader = PdfReader(io.BytesIO(data))
    except Exception as exc:
        raise PDFExtractionError(
            f"Could not read PDF (file may be corrupt or invalid): {exc}"
        ) from exc

    if reader.is_encrypted:
        raise PDFExtractionError(
            "PDF is encrypted or password-protected. Please upload an unencrypted PDF."
        )

    raw_pages: list[str] = []
    try:
        for page in reader.pages:
            raw_pages.append(page.extract_text() or "")
    except Exception as exc:
        raise PDFExtractionError(f"Failed to extract text from PDF: {exc}") from exc

    if not any(p.strip() for p in raw_pages):
        raise PDFExtractionError(
            "No extractable text found in PDF (it appears to be a scanned document). OCR is not enabled."
        )

    cleaned = _clean_pdf_pages(raw_pages)
    if not cleaned.strip():
        raise PDFExtractionError(
            "No usable contract text remained after stripping PDF headers/footers."
        )
    return cleaned


def extract_text_from_docx_bytes(data: bytes) -> str:
    """Extract plain text paragraphs from a .docx file without external dependencies."""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        xml_bytes = zf.read("word/document.xml")
    root = ET.fromstring(xml_bytes)
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    paragraphs: list[str] = []
    for p in root.findall(".//w:p", ns):
        texts = [t.text for t in p.findall(".//w:t", ns) if t.text]
        line = "".join(texts).strip()
        if line:
            paragraphs.append(line)
    return "\n\n".join(paragraphs)


def _register_unicode_fonts() -> tuple[str, str]:
    """Register a Unicode TrueType font (supporting ’ and ₹) for ReportLab."""
    candidates = [
        (r"C:\Windows\Fonts\arial.ttf", r"C:\Windows\Fonts\arialbd.ttf"),
        (r"C:\Windows\Fonts\segoeui.ttf", r"C:\Windows\Fonts\seguisb.ttf"),
        ("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        ("/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf", "/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
    ]
    for reg_path, bold_path in candidates:
        if Path(reg_path).exists():
            try:
                if "AppUnicode" not in pdfmetrics.getRegisteredFontNames():
                    pdfmetrics.registerFont(TTFont("AppUnicode", reg_path))
                bold_name = "AppUnicode"
                if Path(bold_path).exists():
                    if "AppUnicode-Bold" not in pdfmetrics.getRegisteredFontNames():
                        pdfmetrics.registerFont(TTFont("AppUnicode-Bold", bold_path))
                    bold_name = "AppUnicode-Bold"
                return "AppUnicode", bold_name
            except Exception:
                continue
    return "Helvetica", "Helvetica-Bold"


def build_pdf_report(result: PipelineResult) -> bytes:
    """Build a downloadable PDF redline report with full Unicode support and text wrapping."""
    font_reg, font_bold = _register_unicode_fonts()
    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=LETTER,
        leftMargin=0.6 * inch,
        rightMargin=0.6 * inch,
        topMargin=0.6 * inch,
        bottomMargin=0.6 * inch,
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "ReportTitle", parent=styles["Heading1"], fontName=font_bold, fontSize=16, spaceAfter=6
    )
    h2_style = ParagraphStyle(
        "ReportH2", parent=styles["Heading2"], fontName=font_bold, fontSize=12, spaceBefore=10, spaceAfter=4
    )
    body_style = ParagraphStyle(
        "ReportBody", parent=styles["Normal"], fontName=font_reg, fontSize=9.5, leading=13, spaceAfter=3
    )
    warn_style = ParagraphStyle(
        "ReportWarn", parent=body_style, fontName=font_bold, textColor=colors.HexColor("#B42318")
    )
    note_style = ParagraphStyle(
        "ReportNote", parent=body_style, fontName=font_bold, textColor=colors.HexColor("#B54708")
    )

    def p(text: str, style: ParagraphStyle = body_style) -> Paragraph:
        safe = escape(text or "").replace("\n", "<br/>")
        return Paragraph(safe, style)

    decisions = [f.decision for f in result.findings]
    actions = [f.user_action for f in result.findings]

    story = [
        p("Zycus Contract Redlining Report (Customer)", title_style),
        Spacer(1, 4),
    ]

    summary_rows = [
        ["Model", result.model_name, "Clauses Analyzed", str(len(result.clauses))],
        ["Total Findings", str(len(result.findings)), "Gemini API Calls", str(result.api_calls)],
        [
            "AUTO_SUGGEST",
            str(decisions.count("AUTO_SUGGEST")),
            "HUMAN_REVIEW",
            str(decisions.count("HUMAN_REVIEW")),
        ],
        ["COMPLIANT", str(decisions.count("COMPLIANT")), "NO_RULE", str(decisions.count("NO_RULE"))],
        [
            "Accepted / Edited",
            f"{actions.count('accepted')} / {actions.count('edited')}",
            "Rejected / Pending",
            f"{actions.count('rejected')} / {actions.count('pending')}",
        ],
    ]
    summary_table = Table(summary_rows, colWidths=[1.45 * inch, 1.85 * inch, 1.45 * inch, 1.85 * inch])
    summary_table.setStyle(
        TableStyle(
            [
                ("FONTNAME", (0, 0), (-1, -1), font_reg),
                ("FONTNAME", (0, 0), (0, -1), font_bold),
                ("FONTNAME", (2, 0), (2, -1), font_bold),
                ("FONTSIZE", (0, 0), (-1, -1), 9),
                ("BACKGROUND", (0, 0), (-1, -1), colors.HexColor("#F8FAFC")),
                ("GRID", (0, 0), (-1, -1), 0.5, colors.HexColor("#CBD5E1")),
                ("PADDING", (0, 0), (-1, -1), 5),
            ]
        )
    )
    story.extend([summary_table, Spacer(1, 12), p("Findings", h2_style)])

    for f in result.findings:
        final_redline = (
            f.edited_redline.strip()
            if f.user_action == "edited" and f.edited_redline.strip()
            else f.proposed_redline
        )
        ver_label = (
            "PASSED"
            if f.verification_passed is True
            else ("FAILED" if f.verification_passed is False else "N/A")
        )
        if f.retry_count:
            ver_label += f" (retries: {f.retry_count})"

        story.append(
            p(
                f"{f.finding_id} — Clause {f.clause_number}: {f.clause_title} [{f.rule_id}]",
                h2_style,
            )
        )
        story.append(
            p(
                f"Decision: {f.decision}  |  Severity: {f.severity}  |  "
                f"Your Choice: {f.user_action.upper()}  |  Verification: {ver_label}"
            )
        )

        if f.verification_passed is False:
            story.append(p("FLAG: Redline FAILED verification — requires human edit/review.", warn_style))
        elif final_redline and f.user_action == "pending":
            story.append(p("FLAG: Unreviewed redline (pending accept/reject/edit).", note_style))

        story.append(p(f"Reason: {f.reason}"))

        orig_text = f.original_excerpt or f.exact_quote or f.clause_text
        if orig_text:
            story.append(p(f"Original Text: {orig_text}"))
        if final_redline:
            label = "Final Edited Redline" if f.user_action == "edited" else "Proposed Redline"
            story.append(p(f"{label}: {final_redline}"))
        if f.verification_notes:
            story.append(p(f"Verification Notes: {f.verification_notes}"))
        story.append(Spacer(1, 8))

    doc.build(story)
    return buf.getvalue()


def build_markdown_report(result: PipelineResult) -> str:
    """Build a downloadable Markdown redline report."""
    lines = [
        "# Contract Redlining Report (Zycus — Customer)",
        "",
        f"- **Model:** `{result.model_name}`",
        f"- **Clauses Analyzed:** {len(result.clauses)}",
        f"- **Total Findings:** {len(result.findings)}",
        f"- **Gemini API Calls:** {result.api_calls}",
        "",
        "## Findings",
        "",
    ]
    for f in result.findings:
        final_text = (
            f.edited_redline.strip()
            if f.user_action == "edited" and f.edited_redline.strip()
            else f.proposed_redline
        )
        lines.extend(
            [
                f"### {f.finding_id} — Clause {f.clause_number}: {f.clause_title}",
                f"- **Rule:** `{f.rule_id}` ({f.rule_title})",
                f"- **Decision:** `{f.decision}` | **Severity:** `{f.severity}` | **User Action:** `{f.user_action}`",
                f"- **Quote Verified:** `{f.quote_verified}`",
                f"- **Reason:** {f.reason}",
            ]
        )
        if f.exact_quote:
            lines.append(f"- **Exact Quote:** > {f.exact_quote}")
        if final_text:
            lines.extend(
                [
                    f"- **Original Excerpt:** `{f.original_excerpt}`",
                    f"- **Proposed / Final Redline:** `{final_text}`",
                ]
            )
        if f.verification_notes:
            lines.append(f"- **Verification:** {f.verification_notes} (retries: {f.retry_count})")
        lines.append("")
    return "\n".join(lines)


def build_json_report(result: PipelineResult) -> str:
    """Build a downloadable JSON redline report."""
    payload = {
        "model_name": result.model_name,
        "clauses_count": len(result.clauses),
        "api_calls": result.api_calls,
        "findings": [asdict(f) for f in result.findings],
    }
    return json.dumps(payload, indent=2)
