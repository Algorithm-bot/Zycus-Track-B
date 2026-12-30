"""Streamlit UI for Zycus Contract Review — calm, procurement-focused document review."""

from __future__ import annotations

import difflib
import html
import re

import streamlit as st

from src.config import JURISDICTION_PLACEHOLDER, SAMPLE_CONTRACT_PATH, get_api_key
from src.input_validator import validate_contract_input
from src.pipeline import run_pipeline
from src.playbook import load_playbook
from src.redliner import apply_redline_to_clause
from src.report import (
    PDFExtractionError,
    build_clean_contract_parts,
    build_clean_contract_pdf,
    build_json_report,
    build_pdf_report,
    build_report_filenames,
    extract_text_from_docx_bytes,
    extract_text_from_pdf_bytes,
    get_clean_contract_blockers,
)
from src.segmenter import segment_contract

st.set_page_config(
    page_title="Zycus Contract Review",
    layout="wide",
)

# Minimal, high-contrast CSS: sans-serif UI, serif contract text, status-only colors
st.markdown(
    """
    <style>
    [data-testid="stAppDeployButton"],
    [data-testid="stMainMenu"] {
        display: none !important;
    }
    .zycus-rules {
        margin: 0;
        color: #1E293B;
        line-height: 1.5;
    }
    .zycus-rules > div {
        display: grid;
        grid-template-columns: minmax(13rem, 23%) 1fr;
        gap: 1rem;
        padding: 0.55rem 0.75rem;
        border-top: 1px solid #E2E8F0;
    }
    .zycus-rules dt { font-weight: 600; color: #1E40AF; }
    .zycus-rules dd { margin: 0; }
    @media (max-width: 720px) {
        .zycus-rules > div { grid-template-columns: 1fr; gap: 0.2rem; }
    }
    .contract-serif {
        font-family: Georgia, "Times New Roman", serif;
        font-size: 1rem;
        line-height: 1.65;
        color: #0F172A;
        background-color: #FFFFFF;
        border: 1px solid #CBD5E1;
        border-radius: 6px;
        padding: 0.9rem 1.1rem;
        margin: 0.4rem 0 0.75rem 0;
        white-space: pre-wrap;
    }
    .diff-del {
        background-color: #FEE2E2;
        color: #B91C1C;
        text-decoration: line-through;
        padding: 0 2px;
        border-radius: 2px;
    }
    .diff-ins {
        background-color: #DCFCE7;
        color: #15803D;
        text-decoration: underline;
        padding: 0 2px;
        border-radius: 2px;
    }
    .status-pill {
        display: inline-block;
        font-size: 0.78rem;
        font-weight: 600;
        padding: 2px 8px;
        border-radius: 4px;
        margin-right: 6px;
    }
    .pill-review { background-color: #FEF3C7; color: #B45309; border: 1px solid #FDE68A; }
    .pill-suggest { background-color: #DCFCE7; color: #15803D; border: 1px solid #BBF7D0; }
    .pill-norule { background-color: #F1F5F9; color: #475569; border: 1px solid #CBD5E1; }
    .pill-compliant { background-color: #DCFCE7; color: #15803D; border: 1px solid #BBF7D0; }
    .pill-escalate { background-color: #FEE2E2; color: #B91C1C; border: 1px solid #FECACA; }
    .pill-negotiate { background-color: #F1F5F9; color: #475569; border: 1px solid #CBD5E1; }
    .progress-row {
        display: flex;
        justify-content: space-between;
        align-items: center;
        padding: 0.45rem 0.75rem;
        border: 1px solid #E2E8F0;
        border-radius: 6px;
        margin-bottom: 0.35rem;
        background-color: #FFFFFF;
        font-size: 0.92rem;
        color: #0F172A;
    }
    .progress-row-active {
        border-color: #1D4ED8;
        background-color: #F8FAFC;
    }
    .progress-row-failed {
        border-color: #FECACA;
        background-color: #FEF2F2;
        color: #B91C1C;
    }
    </style>
    """,
    unsafe_allow_html=True,
)

DECISION_LABELS = {
    "HUMAN_REVIEW": "Needs your review",
    "AUTO_SUGGEST": "Suggested fix",
    "NO_RULE": "No rule",
    "COMPLIANT": "Compliant",
}

DECISION_PILL_CLASS = {
    "HUMAN_REVIEW": "pill-review",
    "AUTO_SUGGEST": "pill-suggest",
    "NO_RULE": "pill-norule",
    "COMPLIANT": "pill-compliant",
}

SEVERITY_LABELS = {
    "escalate": "Escalate",
    "negotiate": "Negotiate",
}

ACTION_LABELS = {
    "pending": "Pending",
    "accepted": "Accepted",
    "rejected": "Rejected",
    "edited": "Edited",
}


def _word_diff_html(original_text: str, revised_text: str) -> str:
    """Compute an HTML-escaped word-level diff with red strikethrough and green underline."""
    orig_tokens = re.findall(r"\S+|\s+", original_text or "")
    rev_tokens = re.findall(r"\S+|\s+", revised_text or "")
    matcher = difflib.SequenceMatcher(None, orig_tokens, rev_tokens, autojunk=False)
    parts: list[str] = []
    for tag, i1, i2, j1, j2 in matcher.get_opcodes():
        if tag == "equal":
            parts.append(html.escape("".join(orig_tokens[i1:i2])))
        elif tag == "delete":
            chunk = html.escape("".join(orig_tokens[i1:i2]))
            parts.append(f'<span class="diff-del">{chunk}</span>')
        elif tag == "insert":
            chunk = html.escape("".join(rev_tokens[j1:j2]))
            parts.append(f'<span class="diff-ins">{chunk}</span>')
        elif tag == "replace":
            del_chunk = html.escape("".join(orig_tokens[i1:i2]))
            ins_chunk = html.escape("".join(rev_tokens[j1:j2]))
            parts.append(f'<span class="diff-del">{del_chunk}</span>')
            parts.append(f'<span class="diff-ins">{ins_chunk}</span>')
    return "".join(parts)


def _render_clause_redline_html(f) -> str:
    """Render the full clause with inline word-level diff (HTML-escaped)."""
    active_redline = (
        f.edited_redline.strip()
        if f.user_action == "edited" and f.edited_redline.strip()
        else (f.edited_redline.strip() or f.proposed_redline.strip())
    )
    if not active_redline:
        return f'<div class="contract-serif">{html.escape(f.clause_text)}</div>'

    orig_excerpt = f.original_excerpt or f.exact_quote or ""
    revised_clause, applied = apply_redline_to_clause(f.clause_text, orig_excerpt, active_redline)
    if applied:
        diff_inner = _word_diff_html(f.clause_text, revised_clause)
    else:
        diff_inner = _word_diff_html(orig_excerpt or f.clause_text, active_redline)
    return f'<div class="contract-serif">{diff_inner}</div>'


def _finding_sort_key(f) -> tuple[int, int, str]:
    """Sort escalations and items needing review first."""
    sev_rank = 0 if f.severity == "escalate" else 1
    dec_rank = {
        "HUMAN_REVIEW": 0,
        "AUTO_SUGGEST": 1,
        "NO_RULE": 2,
        "COMPLIANT": 3,
    }.get(f.decision, 4)
    return (sev_rank, dec_rank, f.finding_id)


def _plain_rule_name(f) -> str:
    if f.rule_id == "NO_RULE":
        return "Uncovered term"
    if f.rule_id == "ERROR":
        return "Review error"
    return f.rule_title or "Contract term"


def _set_filter(key: str) -> None:
    st.session_state["decision_filter"] = key
    st.session_state["focus_findings"] = True


def _set_action(finding_id: str, action: str, edit_key: str | None = None) -> None:
    res = st.session_state.get("pipeline_result")
    if not res:
        return
    for item in res.findings:
        if item.finding_id == finding_id:
            if edit_key and action in ("accepted", "edited"):
                text = st.session_state.get(edit_key, "").strip()
                changed = text != item.proposed_redline.strip()
                if not text and (item.proposed_redline or action == "edited"):
                    st.session_state["edit_error"] = (finding_id, "Enter replacement wording or reject the change.")
                    return
                if not changed and (action == "edited" or item.verification_passed is False):
                    st.session_state["edit_error"] = (finding_id, "Change the wording before saving an edit.")
                    return
                if changed:
                    item.edited_redline = text
                    action = "edited"
                else:
                    item.edited_redline = ""
            item.user_action = action
            label = "Reopened" if action == "pending" else ACTION_LABELS[action]
            st.session_state["review_notice"] = f"{label} clause {item.clause_number} · {_plain_rule_name(item)}"
            break


def _resolve_finding(finding_id: str) -> None:
    _set_action(finding_id, "pending")
    _set_filter("ALL")


# --- 1. Header ---
st.title("Zycus Contract Review")
rules = load_playbook()
with st.expander(f"Zycus procurement playbook · {len(rules)} contract rules", expanded=True):
    rows = "".join(
        f"<div><dt>{html.escape(rule['title'])}</dt>"
        f"<dd>{html.escape(rule['rule_text'])}</dd></div>"
        for rule in rules
    )
    st.html(f'<dl class="zycus-rules">{rows}</dl>')

# Session state defaults
if "decision_filter" not in st.session_state:
    st.session_state["decision_filter"] = "ALL"

default_sample = (
    SAMPLE_CONTRACT_PATH.read_text(encoding="utf-8") if SAMPLE_CONTRACT_PATH.exists() else ""
)
existing_result = st.session_state.get("pipeline_result")

def _render_progress_row(number: str, title: str, state: str, detail: str) -> str:
    """Render one clause progress row as clean, HTML-escaped markup."""
    row_cls = "progress-row"
    if state == "active":
        row_cls += " progress-row-active"
    elif state == "failed":
        row_cls += " progress-row-failed"

    pill_map = {
        "waiting": ("pill-norule", "Waiting"),
        "active": ("pill-review", detail),
        "compliant": ("pill-compliant", "Compliant"),
        "fixes suggested": ("pill-suggest", "Fixes suggested"),
        "needs your review": ("pill-review", "Needs your review"),
        "no rule": ("pill-norule", "No rule"),
        "failed": ("pill-escalate", "Failed"),
    }
    pill_cls, badge_text = pill_map.get(state, ("pill-norule", detail or state))
    left = f"<strong>Clause {html.escape(number)}:</strong> {html.escape(title)}"
    right = f'<span class="status-pill {pill_cls}">{html.escape(badge_text)}</span>'
    return f'<div class="{row_cls}"><span>{left}</span>{right}</div>'


def _group_logs_by_clause(step_logs: list[str]) -> dict[str, list[str]]:
    """Group raw technical pipeline log lines by clause for Technical details."""
    groups: dict[str, list[str]] = {}
    for line in step_logs:
        m = re.search(r"Clause\s+(\d+(?:\.\d+)*)", line)
        key = f"Clause {m.group(1)}" if m else "General"
        groups.setdefault(key, []).append(line)
    return groups


def _run_review(contract_text: str) -> None:
    """Execute the review pipeline with a plain-language, in-place progress view."""
    active_key = get_api_key()
    if not active_key:
        st.error("The review service is not configured. Please contact your administrator.")
        return
    if not contract_text.strip():
        st.error("Please provide contract text before reviewing.")
        return

    validation = validate_contract_input(contract_text)
    if not validation.valid:
        st.session_state["pipeline_result"] = run_pipeline(
            contract_text=contract_text,
            api_key=active_key,
        )
        st.rerun()
        return

    _, preview_clauses = segment_contract(contract_text)
    total_clauses = max(len(preview_clauses), 1)
    clause_titles = {c.number: c.title for c in preview_clauses}

    progress_bar = st.progress(0.0, text=f"Checking clause 1 of {total_clauses}...")
    row_placeholders = {c.number: st.empty() for c in preview_clauses}
    for c in preview_clauses:
        row_placeholders[c.number].markdown(
            _render_progress_row(c.number, c.title, "waiting", "Waiting"),
            unsafe_allow_html=True,
        )

    state_map: dict[str, tuple[str, str]] = {c.number: ("waiting", "Waiting") for c in preview_clauses}
    active_clause_num: str | None = preview_clauses[0].number if preview_clauses else None
    completed_count = 0

    def on_progress(step: str, msg: str) -> None:
        nonlocal active_clause_num, completed_count
        m_num = re.search(r"Clause\s+(\d+(?:\.\d+)*)", msg)
        c_num = m_num.group(1) if m_num else active_clause_num

        if step == "Retry":
            if active_clause_num and active_clause_num in row_placeholders:
                state_map[active_clause_num] = ("active", "Waiting for the model, retrying")
                row_placeholders[active_clause_num].markdown(
                    _render_progress_row(
                        active_clause_num,
                        clause_titles.get(active_clause_num, ""),
                        "active",
                        "Waiting for the model, retrying",
                    ),
                    unsafe_allow_html=True,
                )
            return

        if step == "Clause Done" and c_num and c_num in row_placeholders:
            outcome = msg.split(":", 1)[1].strip().lower() if ":" in msg else "no rule"
            state_map[c_num] = (outcome, outcome)
            row_placeholders[c_num].markdown(
                _render_progress_row(c_num, clause_titles.get(c_num, ""), outcome, outcome),
                unsafe_allow_html=True,
            )
            completed_count += 1
            progress_bar.progress(
                min(1.0, completed_count / total_clauses),
                text=f"Checked {completed_count} of {total_clauses} clauses",
            )
            return

        if c_num and c_num in row_placeholders:
            active_clause_num = c_num
            idx = next((i + 1 for i, c in enumerate(preview_clauses) if c.number == c_num), 1)
            c_title = clause_titles.get(c_num, "")
            progress_bar.progress(
                min(0.99, (idx - 1) / total_clauses),
                text=f"Checking clause {idx} of {total_clauses}: {c_title}",
            )
            action_text = None
            if step == "Step 2: Analyze" and "error" not in msg.lower():
                action_text = "Reading the clause"
            elif step == "Step 3: Check":
                action_text = "Comparing with the playbook"
            elif step == "Step 4: Redline":
                action_text = (
                    "Waiting for the model, retrying"
                    if "[retry]" in msg.lower()
                    else "Writing a suggested fix"
                )
            elif step == "Step 5: Verify" and "error" not in msg.lower():
                action_text = "Double-checking the fix"

            if action_text:
                state_map[c_num] = ("active", action_text)
                row_placeholders[c_num].markdown(
                    _render_progress_row(c_num, c_title, "active", action_text),
                    unsafe_allow_html=True,
                )

    try:
        res = run_pipeline(
            contract_text=contract_text,
            api_key=active_key,
            on_progress=on_progress,
        )
        for key in list(st.session_state):
            if key == "jurisdiction_choice" or key.startswith("edit_box_"):
                del st.session_state[key]
        st.session_state["pipeline_result"] = res
        st.session_state["decision_filter"] = "ALL"
        st.rerun()
    except Exception as exc:
        st.error(f"Review error: {exc}")


# --- 2. Input (tabs for Paste, Upload, Sample; collapsed after a run) ---
with st.expander("Contract input", expanded=existing_result is None):
    tab_paste, tab_upload, tab_sample = st.tabs(["Paste", "Upload", "Sample"])

    with tab_paste:
        pasted = st.text_area(
            "Paste contract text",
            value=st.session_state.get("pasted_text", ""),
            height=220,
            placeholder="Paste a vendor contract or clause excerpt here...",
            key="paste_box",
        )
        st.session_state["pasted_text"] = pasted
        if st.button("Review pasted contract", type="primary", key="run_paste"):
            _run_review(pasted)

    with tab_upload:
        upload_error = False
        uploaded = st.file_uploader(
            "Upload contract (.txt, .docx, or .pdf)",
            type=["txt", "docx", "pdf"],
        )
        if uploaded is not None:
            raw_bytes = uploaded.read()
            fname = uploaded.name.lower()
            if fname.endswith(".pdf"):
                try:
                    st.session_state["uploaded_text"] = extract_text_from_pdf_bytes(raw_bytes)
                except PDFExtractionError as exc:
                    upload_error = True
                    st.session_state["uploaded_text"] = ""
                    st.error(str(exc))
            elif fname.endswith(".docx"):
                st.session_state["uploaded_text"] = extract_text_from_docx_bytes(raw_bytes)
            else:
                st.session_state["uploaded_text"] = raw_bytes.decode("utf-8", errors="replace")

        if st.session_state.get("uploaded_text"):
            edited_upload = st.text_area(
                "Extracted contract text (editable before running)",
                value=st.session_state["uploaded_text"],
                height=220,
                key="upload_edit_box",
            )
            st.session_state["uploaded_text"] = edited_upload

        if st.button(
            "Review uploaded contract",
            type="primary",
            disabled=upload_error or not bool(st.session_state.get("uploaded_text", "").strip()),
            key="run_upload",
        ):
            _run_review(st.session_state.get("uploaded_text", ""))

    with tab_sample:
        sample_val = st.text_area(
            "Sample vendor agreement",
            value=st.session_state.get("sample_text", default_sample),
            height=220,
            key="sample_box",
        )
        st.session_state["sample_text"] = sample_val
        if st.button("Review sample contract", type="primary", key="run_sample"):
            _run_review(sample_val)

# --- Results Section ---
result = st.session_state.get("pipeline_result")
if result and result.validation_error:
    st.error(result.validation_error)
elif result:
    st.subheader("Review results and downloads", anchor="downloads")
    internal_pdf_name, clean_pdf_name = build_report_filenames(result)
    needs_jurisdiction = any(
        JURISDICTION_PLACEHOLDER in issue for issue in get_clean_contract_blockers(result)
    )
    j_choice = st.session_state.get("jurisdiction_choice", "") if needs_jurisdiction else ""
    blockers = get_clean_contract_blockers(result, j_choice)
    clean_preamble, clean_clauses = build_clean_contract_parts(result, j_choice)
    preview_text = "\n\n".join(filter(None, [clean_preamble, *clean_clauses]))
    st.caption("Client preview · Accepted changes and saved edits are applied. Rejected changes keep the original wording.")
    with st.container(height=220):
        st.markdown(
            f'<div class="contract-serif">{html.escape(preview_text)}</div>',
            unsafe_allow_html=True,
        )
    internal, client, json_export = st.columns([2, 2, 1])
    with internal:
        st.download_button(
            "Internal review report (PDF)",
            data=build_pdf_report(result),
            file_name=internal_pdf_name,
            mime="application/pdf",
            use_container_width=True,
        )
        st.caption("Original report with findings, reasons and review decisions.")
    with client:
        st.download_button(
            "Contract to send (PDF)",
            data=b"" if blockers else build_clean_contract_pdf(result, j_choice),
            file_name=clean_pdf_name,
            mime="application/pdf",
            disabled=bool(blockers),
            type="primary",
            use_container_width=True,
        )
        if blockers:
            st.caption("Client PDF locked")
            st.text(blockers[0])
            if len(blockers) > 1:
                st.caption(f"{len(blockers) - 1} more outstanding")
            st.markdown("[Resolve PDF requirements](#pdf-requirements)")
        else:
            st.caption("Ready to send to the client · Clean contract without review notes.")
    with json_export:
        st.download_button(
            "Download JSON",
            data=build_json_report(result),
            file_name="contract_review_report.json",
            mime="application/json",
            use_container_width=True,
        )

    # 3. Summary counts (must add up to total findings; clicking filters the list)
    decisions = [f.decision for f in result.findings]
    cnt_review = decisions.count("HUMAN_REVIEW")
    cnt_suggest = decisions.count("AUTO_SUGGEST")
    cnt_norule = decisions.count("NO_RULE")
    cnt_compliant = decisions.count("COMPLIANT")
    total_findings = len(result.findings)

    # Review progress count
    reviewed_count = sum(1 for f in result.findings if f.user_action != "pending")
    st.caption(f"{reviewed_count} of {total_findings} reviewed")

    active_filter = st.session_state.get("decision_filter", "ALL")
    with st.container(key="review_filters"):
        c1, c2, c3, c4, c5 = st.columns(5)
    c1.button(
        f"All ({total_findings})",
        key="flt_all",
        use_container_width=True,
        type="primary" if active_filter == "ALL" else "secondary",
        on_click=_set_filter,
        args=("ALL",),
    )
    c2.button(
        f"Needs review ({cnt_review})",
        key="flt_review",
        use_container_width=True,
        type="primary" if active_filter == "HUMAN_REVIEW" else "secondary",
        on_click=_set_filter,
        args=("HUMAN_REVIEW",),
    )
    c3.button(
        f"Suggested fix ({cnt_suggest})",
        key="flt_suggest",
        use_container_width=True,
        type="primary" if active_filter == "AUTO_SUGGEST" else "secondary",
        on_click=_set_filter,
        args=("AUTO_SUGGEST",),
    )
    c4.button(
        f"No rule ({cnt_norule})",
        key="flt_norule",
        use_container_width=True,
        type="primary" if active_filter == "NO_RULE" else "secondary",
        on_click=_set_filter,
        args=("NO_RULE",),
    )
    c5.button(
        f"Compliant ({cnt_compliant})",
        key="flt_compliant",
        use_container_width=True,
        type="primary" if active_filter == "COMPLIANT" else "secondary",
        on_click=_set_filter,
        args=("COMPLIANT",),
    )

    # 4. Findings sorted with escalations and human review first
    sorted_findings = sorted(result.findings, key=_finding_sort_key)
    if active_filter != "ALL":
        visible_findings = [f for f in sorted_findings if f.decision == active_filter]
    else:
        visible_findings = sorted_findings

    reviewed = [f for f in visible_findings if f.user_action != "pending"]
    pending = [f for f in visible_findings if f.user_action == "pending"]
    notice = st.session_state.pop("review_notice", None)
    if notice:
        st.toast(notice)
    edit_error = st.session_state.pop("edit_error", None)

    if not visible_findings:
        empty_message = {
            "ALL": "No findings for this contract.",
            "HUMAN_REVIEW": "No findings need your review.",
            "AUTO_SUGGEST": "No suggested fixes for this contract.",
            "NO_RULE": "No findings are outside the playbook.",
            "COMPLIANT": "No compliant findings for this contract.",
        }
        st.info(empty_message[active_filter])
    else:
        category = DECISION_LABELS.get(active_filter, "All findings")
        st.subheader(f"{category} · {len(visible_findings)} of {total_findings}")

    if reviewed:
        with st.expander(f"Reviewed ({len(reviewed)})"):
            for item in reviewed:
                detail, reopen = st.columns([4, 1])
                detail.write(f"Clause {item.clause_number} · {_plain_rule_name(item)} · {ACTION_LABELS[item.user_action]}")
                if item.user_action == "edited":
                    detail.text(item.edited_redline)
                elif item.user_action == "accepted" and item.proposed_redline:
                    detail.text(item.proposed_redline)
                else:
                    detail.text(item.clause_text)
                reopen.button("Reopen", key=f"reopen_{item.finding_id}", on_click=_set_action,
                              args=(item.finding_id, "pending"))
    if blockers or needs_jurisdiction:
        st.subheader("Client PDF requirements", anchor="pdf-requirements")
    if blockers:
        if not pending and reviewed:
            st.warning("No pending decisions in this view. The full contract still needs attention.")
        for issue in blockers:
            st.text(issue)
        if active_filter != "ALL" and any(
            f.user_action == "pending" and f.decision != active_filter
            and (f.decision in ("HUMAN_REVIEW", "AUTO_SUGGEST") or f.proposed_redline)
            for f in result.findings
        ):
            st.button("Show all pending decisions", key="show_pending", on_click=_set_filter, args=("ALL",))
        for item in result.findings:
            if item.user_action not in ("accepted", "edited"):
                continue
            label = f"Clause {item.clause_number} ({item.clause_title}), {item.finding_id} "
            if any(issue.startswith(label) for issue in blockers):
                st.button(
                    f"Reopen clause {item.clause_number} · {item.finding_id}",
                    key=f"resolve_{item.finding_id}", on_click=_resolve_finding,
                    args=(item.finding_id,),
                )
    if needs_jurisdiction:
        st.text_input(
            "Governing law / jurisdiction",
            key="jurisdiction_choice",
            placeholder="Enter the agreed jurisdiction",
            help="Press Enter to apply the jurisdiction to the client PDF.",
        )
    if not blockers and (needs_jurisdiction or (reviewed and not pending)):
        st.success("The client PDF is ready. [Go to downloads](#downloads)")

    for f in pending:
        status_label = DECISION_LABELS.get(f.decision, f.decision)
        pill_cls = DECISION_PILL_CLASS.get(f.decision, "pill-norule")
        sev_label = SEVERITY_LABELS.get(f.severity, f.severity.title())
        sev_cls = "pill-escalate" if f.severity == "escalate" else "pill-negotiate"
        rule_label = _plain_rule_name(f)
        action_label = ACTION_LABELS.get(f.user_action, f.user_action.title())

        def _render_finding_body(item=f) -> None:
            st.markdown(
                f'<span class="status-pill {pill_cls}">{html.escape(status_label)}</span>'
                f'<span class="status-pill {sev_cls}">{html.escape(sev_label)}</span>'
                f'<span class="status-pill pill-norule">Choice: {html.escape(action_label)}</span>',
                unsafe_allow_html=True,
            )
            st.write(item.reason)

            # 5. Redline: full clause with word-level diff (HTML-escaped)
            if item.proposed_redline or item.decision in ("HUMAN_REVIEW", "AUTO_SUGGEST"):
                if item.verification_passed is False:
                    st.error(
                        "Verification failed — this redline did not pass review and must be edited before accepting."
                    )
                st.markdown(_render_clause_redline_html(item), unsafe_allow_html=True)

                edit_key = f"edit_box_{item.finding_id}"
                # Submit the current draft and decision together. Ctrl+Enter
                # invokes the first submit button, so Save edit must come first.
                with st.form(f"decision_{item.finding_id}", border=False):
                    st.text_area(
                        "Edit replacement wording",
                        value=item.edited_redline or item.proposed_redline,
                        key=edit_key,
                        height=90,
                    )
                    if edit_error and edit_error[0] == item.finding_id:
                        st.warning(edit_error[1])
                    save, accept, reject, _ = st.columns([1, 1, 1, 3])
                    save.form_submit_button(
                        "Save edit", key=f"edt_{item.finding_id}", width="stretch",
                        on_click=_set_action, args=(item.finding_id, "edited", edit_key),
                    )
                    accept.form_submit_button(
                        "Accept", key=f"acc_{item.finding_id}", width="stretch",
                        disabled=item.verification_passed is False,
                        on_click=_set_action, args=(item.finding_id, "accepted", edit_key),
                    )
                    reject.form_submit_button(
                        "Reject", key=f"rej_{item.finding_id}", width="stretch",
                        on_click=_set_action, args=(item.finding_id, "rejected"),
                    )
            else:
                # NO_RULE or COMPLIANT without redline
                st.markdown(
                    f'<div class="contract-serif">{html.escape(item.clause_text)}</div>',
                    unsafe_allow_html=True,
                )
                b1, b2, _ = st.columns([1, 1, 4])
                b1.button(
                    "Acknowledge",
                    key=f"acc_{item.finding_id}",
                    use_container_width=True,
                    on_click=_set_action,
                    args=(item.finding_id, "accepted"),
                )
                b2.button(
                    "Reject",
                    key=f"rej_{item.finding_id}",
                    use_container_width=True,
                    on_click=_set_action,
                    args=(item.finding_id, "rejected"),
                )

        if f.decision == "COMPLIANT" and active_filter == "ALL":
            with st.expander(
                f"Clause {f.clause_number}: {f.clause_title} — {rule_label} ({status_label})",
                expanded=False,
            ):
                _render_finding_body(f)
        else:
            with st.container(border=True):
                st.markdown(f"**Clause {f.clause_number}: {f.clause_title}** — {rule_label}")
                _render_finding_body(f)

    # Keep the buttons and first matching clause together on filter clicks only.
    if st.session_state.pop("focus_findings", False):
        st.html(
            """
            <script>
            requestAnimationFrame(() => {
                const filters = document.querySelector(".st-key-review_filters");
                if (filters) {
                    filters.style.scrollMarginTop = "4rem";
                    filters.scrollIntoView({block: "start"});
                }
            });
            </script>
            """,
            unsafe_allow_javascript=True,
        )

if result:
    with st.expander("Technical details", expanded=False):
        st.caption(f"Model used: {result.model_name} | Gemini API calls: {result.api_calls}")
        if result.step_logs:
            st.markdown("**Pipeline Log (grouped by clause)**")
            for group_name, lines in _group_logs_by_clause(result.step_logs).items():
                st.markdown(f"*{group_name}*")
                st.code("\n".join(lines), language="text")
