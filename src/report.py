"""Report generation (Markdown, JSON, PDF) and document text extraction (.docx, .pdf)."""

from __future__ import annotations

import io
import json
import re
import zipfile
import xml.etree.ElementTree as ET
from collections import Counter
from dataclasses import asdict
from datetime import date
from pathlib import Path
from xml.sax.saxutils import escape

from pypdf import PdfReader
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER, TA_JUSTIFY
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import inch
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from src.config import JURISDICTION_PLACEHOLDER
from src.models import Clause, PipelineResult
from src.redliner import apply_redline_to_clause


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
        p("INTERNAL REVIEW REPORT — Zycus Contract Redlining (Customer)", title_style),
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


def sanitize_filename_part(value: str, fallback: str = "Document") -> str:
    """Remove unsafe filename characters and collapse underscores."""
    cleaned = re.sub(r"[^A-Za-z0-9]+", "_", (value or "").strip()).strip("_")
    return cleaned[:60] if cleaned else fallback


def extract_contract_metadata(preamble: str, clauses: list[Clause]) -> tuple[str, str]:
    """Extract (vendor_name, agreement_title) from contract text without hardcoding."""
    lines = [ln.strip() for ln in (preamble or "").splitlines() if ln.strip()]
    agreement_title = "Agreement"
    for ln in lines:
        if len(ln) <= 80 and not ln.lower().startswith(("this ", "between ", "entered ")):
            agreement_title = ln
            break

    search_text = preamble or ""
    if not search_text and clauses:
        search_text = clauses[0].text

    vendor_name = "Vendor"
    m_vendor = re.search(
        r"(?:between|and)\s+([A-Z][A-Za-z0-9&.,'\-\s]{1,70}?)\s*\(\s*\"?(?:Vendor|Provider|Supplier|Contractor)\"?\s*\)",
        search_text,
        re.IGNORECASE,
    )
    if m_vendor:
        vendor_name = m_vendor.group(1).strip().rstrip(",")

    return vendor_name, agreement_title


def build_report_filenames(result: PipelineResult, today: date | None = None) -> tuple[str, str]:
    """Return (internal_report_filename, clean_contract_filename)."""
    d_str = (today or date.today()).isoformat()
    vendor_raw, title_raw = extract_contract_metadata(result.preamble, result.clauses)
    vendor = sanitize_filename_part(vendor_raw, "Vendor")
    title = sanitize_filename_part(title_raw, "Agreement")
    return (
        f"INTERNAL_Review_{vendor}_{d_str}.pdf",
        f"{vendor}_{title}_{d_str}.pdf",
    )


def _register_serif_fonts() -> tuple[str, str]:
    """Register a Unicode serif TrueType font for clean contract PDFs."""
    candidates = [
        (r"C:\Windows\Fonts\times.ttf", r"C:\Windows\Fonts\timesbd.ttf"),
        (r"C:\Windows\Fonts\georgia.ttf", r"C:\Windows\Fonts\georgiab.ttf"),
        ("/usr/share/fonts/truetype/dejavu/DejaVuSerif.ttf", "/usr/share/fonts/truetype/dejavu/DejaVuSerif-Bold.ttf"),
        ("/usr/share/fonts/truetype/liberation/LiberationSerif-Regular.ttf", "/usr/share/fonts/truetype/liberation/LiberationSerif-Bold.ttf"),
    ]
    for reg_path, bold_path in candidates:
        if Path(reg_path).exists():
            try:
                if "ContractSerif" not in pdfmetrics.getRegisteredFontNames():
                    pdfmetrics.registerFont(TTFont("ContractSerif", reg_path))
                bold_name = "ContractSerif"
                if Path(bold_path).exists():
                    if "ContractSerif-Bold" not in pdfmetrics.getRegisteredFontNames():
                        pdfmetrics.registerFont(TTFont("ContractSerif-Bold", bold_path))
                    bold_name = "ContractSerif-Bold"
                return "ContractSerif", bold_name
            except Exception:
                continue
    return "Times-Roman", "Times-Bold"


def build_clean_contract_parts(
    result: PipelineResult,
    jurisdiction_choice: str = "",
) -> tuple[str, list[str]]:
    """Build (preamble, list_of_clause_texts) applying ONLY accepted or edited redlines."""
    j_val = (jurisdiction_choice or "").strip()
    by_clause: dict[str, list] = {}
    for f in result.findings:
        by_clause.setdefault(f.clause_number, []).append(f)

    clean_clauses: list[str] = []
    for clause in result.clauses:
        current_text = clause.text
        for f in by_clause.get(clause.number, []):
            if f.user_action not in ("accepted", "edited"):
                continue
            replacement = (
                f.edited_redline.strip()
                if f.user_action == "edited" and f.edited_redline.strip()
                else f.proposed_redline.strip()
            )
            if not replacement:
                continue
            orig_excerpt = f.original_excerpt or f.exact_quote or ""
            updated, applied = apply_redline_to_clause(current_text, orig_excerpt, replacement)
            if applied:
                current_text = updated
            else:
                current_text = replacement

        if j_val and JURISDICTION_PLACEHOLDER in current_text:
            current_text = current_text.replace(JURISDICTION_PLACEHOLDER, j_val)
        clean_clauses.append(current_text)

    return result.preamble, clean_clauses


def get_clean_contract_blockers(
    result: PipelineResult,
    jurisdiction_choice: str = "",
) -> list[str]:
    """Return reasons why the clean contract cannot be downloaded yet."""
    blockers: list[str] = []
    for f in result.findings:
        if f.decision in ("HUMAN_REVIEW", "AUTO_SUGGEST") and f.user_action == "pending":
            blockers.append(
                f"Clause {f.clause_number} ({f.clause_title}): undecided item — choose Accept, Edit, or Reject."
            )

    preamble, clean_clauses = build_clean_contract_parts(result, jurisdiction_choice)
    full_text = "\n".join([preamble, *clean_clauses])
    if JURISDICTION_PLACEHOLDER in full_text:
        blockers.append(
            f"Placeholder {JURISDICTION_PLACEHOLDER} remains in the contract — enter a governing law / jurisdiction."
        )
    return blockers


def build_clean_contract_pdf(
    result: PipelineResult,
    jurisdiction_choice: str = "",
) -> bytes:
    """Build a clean, formatted contract PDF with serif font, bold headings, justified text, and page numbers."""
    font_reg, font_bold = _register_serif_fonts()
    _, agreement_title = extract_contract_metadata(result.preamble, result.clauses)
    preamble, clean_clauses = build_clean_contract_parts(result, jurisdiction_choice)

    buf = io.BytesIO()
    doc = SimpleDocTemplate(
        buf,
        pagesize=LETTER,
        leftMargin=0.85 * inch,
        rightMargin=0.85 * inch,
        topMargin=0.85 * inch,
        bottomMargin=0.85 * inch,
        title=agreement_title,
        author="",
        subject="",
        creator="",
    )

    styles = getSampleStyleSheet()
    title_style = ParagraphStyle(
        "ContractTitle",
        parent=styles["Normal"],
        fontName=font_bold,
        fontSize=14,
        leading=18,
        alignment=TA_CENTER,
        spaceAfter=12,
    )
    body_style = ParagraphStyle(
        "ContractBody",
        parent=styles["Normal"],
        fontName=font_reg,
        fontSize=10.5,
        leading=15,
        alignment=TA_JUSTIFY,
        spaceAfter=9,
    )

    story = []
    preamble_lines = [ln.strip() for ln in (preamble or "").splitlines() if ln.strip()]
    for idx, ln in enumerate(preamble_lines):
        if idx == 0 and len(ln) <= 80 and not ln.lower().startswith(("this ", "between ", "entered ")):
            story.append(Paragraph(escape(ln), title_style))
        else:
            story.append(Paragraph(escape(ln), body_style))

    heading_re = re.compile(
        r"^((?:(?:Section|Article|Clause)\s+)?\d+(?:\.\d+)*[.)]\s+[A-Z][A-Za-z0-9 &/,_-]{1,60}?(?:\.|:|\s[-–—]))\s*(.*)$",
        re.DOTALL,
    )
    for clause_text in clean_clauses:
        m = heading_re.match(clause_text.strip())
        if m:
            head = escape(m.group(1).strip())
            rest = escape(m.group(2).strip())
            markup = f"<b>{head}</b> {rest}" if rest else f"<b>{head}</b>"
        else:
            markup = escape(clause_text.strip())
        story.append(Paragraph(markup.replace("\n", "<br/>"), body_style))

    def _draw_page_number(canvas_obj, _doc) -> None:
        canvas_obj.saveState()
        canvas_obj.setFont(font_reg, 9)
        canvas_obj.drawCentredString(LETTER[0] / 2.0, 0.5 * inch, f"Page {canvas_obj.getPageNumber()}")
        canvas_obj.restoreState()

    doc.build(story, onFirstPage=_draw_page_number, onLaterPages=_draw_page_number)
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
