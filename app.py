"""Streamlit UI for the Zycus Contract Redlining Agent."""

from __future__ import annotations

import streamlit as st

from src.config import AVAILABLE_MODELS, DEFAULT_MODEL, SAMPLE_CONTRACT_PATH, get_api_key
from src.pipeline import run_pipeline
from src.playbook import load_playbook
from src.report import (
    PDFExtractionError,
    build_json_report,
    build_markdown_report,
    build_pdf_report,
    extract_text_from_docx_bytes,
    extract_text_from_pdf_bytes,
)

st.set_page_config(
    page_title="Zycus Contract Redlining Agent",
    page_icon="⚖️",
    layout="wide",
)

st.title("Zycus Contract Redlining Agent")
st.caption("Representing Zycus (Customer) — 5-step playbook-driven contract review")

# Sidebar: Configuration & Playbook reference
with st.sidebar:
    st.header("Configuration")
    model_choice = st.selectbox(
        "Gemini Model",
        options=AVAILABLE_MODELS,
        index=AVAILABLE_MODELS.index(DEFAULT_MODEL) if DEFAULT_MODEL in AVAILABLE_MODELS else 0,
    )
    detected_key = get_api_key()
    api_key_input = st.text_input(
        "GEMINI_API_KEY (optional override)",
        type="password",
        help="Uses GEMINI_API_KEY env var or Streamlit secrets by default.",
    )
    if detected_key:
        st.success("API key detected from environment / secrets.")
    elif api_key_input:
        st.info("Using API key entered in sidebar.")
    else:
        st.warning("No GEMINI_API_KEY detected. Set env var, secrets.toml, or enter above.")

    st.divider()
    st.header("Zycus Playbook (7 Rules)")
    for rule in load_playbook():
        with st.expander(f"{rule['rule_id']}: {rule['title']}"):
            st.write(rule["rule_text"])
            st.caption(f"Why: {rule['why_it_matters']}")

# Main input area: Upload or paste (sample preloaded)
default_sample = SAMPLE_CONTRACT_PATH.read_text(encoding="utf-8") if SAMPLE_CONTRACT_PATH.exists() else ""

col_upload, col_info = st.columns([1, 2])
with col_upload:
    uploaded = st.file_uploader("Upload contract (.txt, .docx, or .pdf)", type=["txt", "docx", "pdf"])

upload_error = False
if uploaded is not None:
    raw_bytes = uploaded.read()
    fname = uploaded.name.lower()
    if fname.endswith(".pdf"):
        try:
            contract_input = extract_text_from_pdf_bytes(raw_bytes)
        except PDFExtractionError as exc:
            upload_error = True
            contract_input = ""
            st.error(str(exc))
    elif fname.endswith(".docx"):
        contract_input = extract_text_from_docx_bytes(raw_bytes)
    else:
        contract_input = raw_bytes.decode("utf-8", errors="replace")
else:
    contract_input = st.session_state.get("contract_text", default_sample)

contract_text = st.text_area(
    "Contract Text (sample preloaded — edit or paste any contract)",
    value=contract_input,
    height=260,
)
st.session_state["contract_text"] = contract_text

run_clicked = st.button(
    "Run Redlining Pipeline",
    type="primary",
    use_container_width=True,
    disabled=upload_error,
)

if run_clicked:
    active_key = api_key_input.strip() if api_key_input.strip() else None
    if not (active_key or detected_key):
        st.error("Missing GEMINI_API_KEY. Please set it in your environment, Streamlit secrets, or sidebar.")
    elif not contract_text.strip():
        st.error("Please provide contract text to analyze.")
    else:
        progress_box = st.status("Running 5-step pipeline...", expanded=True)
        step_log_placeholder = progress_box.empty()
        live_logs: list[str] = []

        def on_progress(step: str, msg: str) -> None:
            live_logs.append(f"**{step}** — {msg}")
            step_log_placeholder.markdown("\n\n".join(live_logs[-12:]))

        try:
            result = run_pipeline(
                contract_text=contract_text,
                model_name=model_choice,
                api_key=active_key,
                on_progress=on_progress,
            )
            st.session_state["pipeline_result"] = result
            if result.validation_error:
                progress_box.update(label=result.validation_error, state="error", expanded=False)
            else:
                progress_box.update(
                    label=f"Pipeline complete — {len(result.findings)} finding(s), {result.api_calls} API call(s)",
                    state="complete",
                    expanded=False,
                )
        except Exception as exc:
            progress_box.update(label="Pipeline failed", state="error")
            st.error(f"Pipeline error: {exc}")

result = st.session_state.get("pipeline_result")
if result and result.validation_error:
    st.error(result.validation_error)
elif result:
    st.divider()
    m1, m2, m3, m4, m5 = st.columns(5)
    decisions = [f.decision for f in result.findings]
    m1.metric("Clauses", len(result.clauses))
    m2.metric("AUTO_SUGGEST", decisions.count("AUTO_SUGGEST"))
    m3.metric("HUMAN_REVIEW", decisions.count("HUMAN_REVIEW"))
    m4.metric("COMPLIANT", decisions.count("COMPLIANT"))
    m5.metric("API Calls", result.api_calls)

    with st.expander("Pipeline Step Log", expanded=False):
        st.code("\n".join(result.step_logs), language="text")

    st.subheader("Findings & Redlines")
    badge_colors = {
        "AUTO_SUGGEST": "green",
        "HUMAN_REVIEW": "orange",
        "NO_RULE": "gray",
        "COMPLIANT": "blue",
    }

    for f in result.findings:
        color = badge_colors.get(f.decision, "gray")
        header = (
            f"**{f.finding_id}** | Clause {f.clause_number}: {f.clause_title} — "
            f":{color}[**{f.decision}**] | Severity: `{f.severity}` | Rule: `{f.rule_id}`"
        )
        with st.container(border=True):
            st.markdown(header)
            st.write(f"**Reason:** {f.reason}")
            if f.exact_quote:
                q_status = "verified" if f.quote_verified else "NOT FOUND verbatim"
                st.caption(f"Exact quote ({q_status}): \"{f.exact_quote}\"")

            if f.proposed_redline or f.decision in ("AUTO_SUGGEST", "HUMAN_REVIEW"):
                if f.verification_passed is False:
                    st.warning(
                        f"Verification FAILED: {f.verification_notes} — Edit the redline below before accepting."
                    )
                c_orig, c_red = st.columns(2)
                with c_orig:
                    st.markdown("**Original**")
                    st.info(f.original_excerpt or f.clause_text)
                with c_red:
                    label = (
                        "**Proposed Redline (Verification Failed)**"
                        if f.verification_passed is False
                        else "**Proposed Redline**"
                    )
                    st.markdown(label)
                    edited_val = st.text_area(
                        f"Edit redline ({f.finding_id})",
                        value=f.edited_redline or f.proposed_redline,
                        key=f"edit_{f.finding_id}",
                        height=110,
                        label_visibility="collapsed",
                    )
                    if edited_val != f.proposed_redline:
                        f.edited_redline = edited_val

                has_edited = bool(edited_val.strip()) and (
                    edited_val.strip() != (f.proposed_redline or "").strip()
                )
                accept_disabled = f.verification_passed is False and not has_edited

                b1, b2, b3, b_stat = st.columns([1, 1, 1, 3])
                if b1.button("Accept", key=f"acc_{f.finding_id}", disabled=accept_disabled):
                    f.user_action = "accepted"
                if b2.button("Reject", key=f"rej_{f.finding_id}"):
                    f.user_action = "rejected"
                if b3.button("Save Edit", key=f"sav_{f.finding_id}"):
                    f.edited_redline = edited_val
                    f.user_action = "edited"
                b_stat.caption(
                    f"Action: `{f.user_action}`"
                    + (f" | Verification: {f.verification_notes}" if f.verification_notes else "")
                )

    st.divider()
    d1, d2, d3 = st.columns(3)
    with d1:
        st.download_button(
            "Download Report (PDF)",
            data=build_pdf_report(result),
            file_name="redline_report.pdf",
            mime="application/pdf",
            use_container_width=True,
        )
    with d2:
        st.download_button(
            "Download Report (Markdown)",
            data=build_markdown_report(result),
            file_name="redline_report.md",
            mime="text/markdown",
            use_container_width=True,
        )
    with d3:
        st.download_button(
            "Download Report (JSON)",
            data=build_json_report(result),
            file_name="redline_report.json",
            mime="application/json",
            use_container_width=True,
        )
