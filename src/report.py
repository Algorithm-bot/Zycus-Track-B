"""Report generation (JSON, PDF) and document text extraction (.docx, .pdf)."""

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
    cleaned = re.sub(r"[\W_]+", "_", (value or "").strip()).strip("_")
    return cleaned[:60].rstrip("_") or fallback


def extract_contract_metadata(preamble: str, clauses: list[Clause]) -> tuple[str, str]:
    """Extract (vendor_name, agreement_title) from contract text without hardcoding."""
    search_text = _plain_text(preamble + "\n" + "\n".join(c.text for c in clauses[:3]))
    first = next((line.strip() for line in search_text.splitlines() if line.strip()), "")
    agreement_title = first if _is_title(first) else "Agreement"
    role = r"(?:Vendor|Provider|Supplier|Contractor|Service Provider)"
    vendor = re.search(rf"^\s*{role}\s*:\s*([^\n(]+)", search_text, re.I | re.M)
    if not vendor:
        vendor = re.search(
            rf"(?:\bbetween\b|\band\b|^(?!.*\bbetween\b))\s*"
            rf"([^()\n]{{1,150}}?)\s*\(\s*(?:the\s+)?[\"'“‘]?{role}[\"'”’]?\s*\)",
            search_text, re.I | re.M,
        )
    vendor_name = vendor[1].strip().rstrip(",") if vendor else "Vendor"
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


_NUMBER = r"(?:(?:Section|Article|Clause)\s+\d+(?:\.\d+)*[.)]?|\d+(?:\.\d+)*[.)]|\d+(?:\.\d+)+)[ \t]+"
_HEADING = re.compile(
    rf"^({_NUMBER}(?:(?![^\n.:]*\b(?:shall|must|will|may|\d+)\b)"
    r"(?:[^\n.:]{1,100}?(?:[.:]| [–—-])(?=\s)|[^\n.:]{1,85}(?=\n)))?)",
    re.IGNORECASE,
)
_PLACEHOLDER = re.compile(
    r"\[[^\]\n]+\]|\{\{[^{}\n]+\}\}|\{[A-Z][A-Z0-9_ ]*\}|"
    r"<[A-Z][A-Z0-9_ ]*>|\b(?:TBD|TBC|TO BE FILLED)\b|_{3,}"
)


def _plain_text(text: str) -> str:
    """Strip formatting after matching against the unmodified source."""
    text = re.sub(r"(?m)^[ \t]*(?:#{1,6}|>|[-*+])\s+", "", text)
    text = re.sub(r"\[([^\]\n]+)\]\(([^)\n]+)\)", r"\1 (\2)", text)
    return re.sub(r"(?<!\w)(\*{1,2}|_{1,2}|\x60)(?=\S)(.+?)(?<=\S)\1(?!\w)", r"\2", text)


def _is_title(line: str) -> bool:
    return bool(line and len(line) <= 150 and not re.match(
        rf"(?:{_NUMBER}|this |between |entered |vendor:|customer:)", line, re.IGNORECASE
    ))


def _prepare_contract(result: PipelineResult, jurisdiction: str) -> tuple[str, list[str], list[str]]:
    blockers = []
    # Resolve every edit against the same original, even when a replacement
    # introduces words that another finding targets.
    edits: dict[int, list[tuple[int, int, str]]] = {}
    for f in result.findings:
        label = f"Clause {f.clause_number} ({f.clause_title}), {f.finding_id}"
        if f.user_action == "pending":
            if f.decision in ("HUMAN_REVIEW", "AUTO_SUGGEST") or f.proposed_redline:
                blockers.append(f"{label} needs a decision. Accept, edit or reject it.")
            continue
        if f.user_action not in ("accepted", "edited"):
            continue
        replacement = (f.edited_redline if f.user_action == "edited" else f.proposed_redline).strip()
        if not replacement:
            if f.user_action == "edited" or f.decision == "AUTO_SUGGEST":
                blockers.append(f"{label} needs replacement text or rejection.")
            continue

        candidates = [i for i, c in enumerate(result.clauses) if c.number == f.clause_number]
        if len(candidates) > 1:
            candidates = [i for i in candidates if result.clauses[i].text == f.clause_text]
        tokens = (f.original_excerpt or f.exact_quote).split()
        pattern = r"\s+".join(map(re.escape, tokens))
        matches = [(i, m) for i in candidates if pattern
                   for m in re.finditer(pattern, result.clauses[i].text)]
        if len(matches) != 1:
            blockers.append(f"{label} has no unique source match. Reject it or review the source again.")
            continue
        i, match = matches[0]
        start, end = match.span()
        source = result.clauses[i].text
        heading = _HEADING.match(source)
        if heading and start < heading.end():
            prefix = source[start:heading.end()].rstrip()
            if end <= heading.end():
                blockers.append(f"{label} changes the heading. Reject it to keep the original heading.")
                continue
            if prefix and (replacement == prefix or replacement.startswith(prefix + " ") or replacement.startswith(prefix + "\n")):
                replacement = replacement[len(prefix):].lstrip()
            elif _HEADING.match(replacement):
                blockers.append(f"{label} needs an edit to retain the original numbering and heading.")
                continue
            start = heading.end()
            while start < end and source[start].isspace():
                start += 1
            if not replacement or start >= end:
                blockers.append(f"{label} needs clause wording or rejection.")
                continue
        spans = edits.setdefault(i, [])
        if any(start < right and end > left for left, right, _ in spans):
            blockers.append(f"{label} overlaps another change. Reject one of the overlapping changes.")
            continue
        spans.append((start, end, replacement))

    def finish(text: str, location: str) -> str:
        if jurisdiction.strip():
            text = text.replace(JURISDICTION_PLACEHOLDER, jurisdiction.strip())
        text = _plain_text(text)
        if re.search(r"~~.+?~~|</?(?:del|ins)>|\bZycus\s+review\b|"
                     r"^\s*(?:severity|risk note|playbook rule|verification notes|findings?|reason|model)\s*:",
                     text, re.I | re.M):
            blockers.append(f"{location} contains review notes or change marks. Remove them before sending.")
        for token in dict.fromkeys(_PLACEHOLDER.findall(text)):
            action = "Enter the jurisdiction." if token == JURISDICTION_PLACEHOLDER else "Complete the source or edit the wording."
            blockers.append(f"{location} contains {token}. {action}")
        return text

    preamble = finish(result.preamble, "Preamble")
    clauses = []
    for i, clause in enumerate(result.clauses):
        text = clause.text
        for start, end, replacement in sorted(edits.get(i, []), reverse=True):
            text = text[:start] + replacement + text[end:]
        clauses.append(finish(text, f"Clause {clause.number}"))
    return preamble, clauses, blockers


def build_clean_contract_parts(result: PipelineResult, jurisdiction_choice: str = "") -> tuple[str, list[str]]:
    preamble, clauses, _ = _prepare_contract(result, jurisdiction_choice)
    return preamble, clauses


def get_clean_contract_blockers(result: PipelineResult, jurisdiction_choice: str = "") -> list[str]:
    return _prepare_contract(result, jurisdiction_choice)[2]


def build_clean_contract_pdf(result: PipelineResult, jurisdiction_choice: str = "") -> bytes:
    """Generate the sendable PDF only after the reviewed draft passes all checks."""
    preamble, clean_clauses, blockers = _prepare_contract(result, jurisdiction_choice)
    if blockers:
        raise ValueError("\n".join(blockers))
    font_reg, font_bold = _register_serif_fonts()
    pdfmetrics.registerFontFamily("ContractSerif", normal=font_reg, bold=font_bold)
    _, agreement_title = extract_contract_metadata(preamble, result.clauses)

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
    for part in [preamble, *clean_clauses]:
        for line in part.splitlines():
            line = line.strip()
            if not line:
                continue
            if not story and _is_title(line):
                story.append(Paragraph(escape(line), title_style))
                continue
            heading = _HEADING.match(line + "\n")
            if heading:
                markup = f"<b>{escape(heading[1])}</b>{escape(line[heading.end():])}"
            else:
                markup = escape(line)
            story.append(Paragraph(markup, body_style))

    def _draw_page_number(canvas_obj, _doc) -> None:
        canvas_obj.saveState()
        canvas_obj.setFont(font_reg, 9)
        canvas_obj.drawCentredString(LETTER[0] / 2.0, 0.5 * inch, f"Page {canvas_obj.getPageNumber()}")
        canvas_obj.restoreState()

    doc.build(story, onFirstPage=_draw_page_number, onLaterPages=_draw_page_number)
    return buf.getvalue()


def build_json_report(result: PipelineResult) -> str:
    """Build a downloadable JSON redline report."""
    payload = {
        "model_name": result.model_name,
        "clauses_count": len(result.clauses),
        "api_calls": result.api_calls,
        "findings": [asdict(f) for f in result.findings],
    }
    return json.dumps(payload, indent=2)
