# Zycus Contract Review architecture

The application reviews a vendor agreement from the customer's perspective. It extracts facts, checks them against seven procurement rules, drafts targeted changes, and lets a reviewer decide which changes belong in the final contract.

**Start with the [payment example](#a-payment-clause-from-input-to-export)** to follow one sentence through the system. For implementation details, see the [pipeline](#review-pipeline), [agent roles](#how-the-three-gemini-roles-work), [decision rules](#how-python-assigns-a-decision), [exports](#reviewer-actions-and-exports), and [operations](#runtime-and-troubleshooting).

The diagrams use Mermaid and render in GitHub's Markdown preview.

## System boundaries

```mermaid
flowchart LR
    User["Reviewer in browser"]
    subgraph Server["Python application"]
        UI["Streamlit UI"]
        State[("Session state")]
        P["Review pipeline"]
        Rules["Playbook lookup and checks"]
        Client["GeminiService"]
        Reports["Document extraction and export"]
    end
    Files[("Playbook and sample files")]
    Google["Google Gemini API"]
    User -->|Contract and decisions| UI
    UI <-->|Current review| State
    UI -->|Text| P
    P -->|Progress and result| UI
    P <--> Rules
    Files --> Rules
    Files --> UI
    P <--> Client
    Client <-->|Prompts and JSON| Google
    UI <--> Reports
    Reports -->|PDF and JSON via UI| User
```

[app.py](app.py) exposes the Streamlit ASGI app for deployment and runs [contract_ui.py](contract_ui.py) through Streamlit navigation when launched directly. Both paths use the same Python modules. There is no separate agent server, queue, vector database, or durable review database.

The browser sends a document to the Python application. The server extracts text and calls Gemini with a server-side key. **Each analysis request includes the full contract text**, even when the interface shows just one active clause. This gives the analyzer cross-clause context and increases the amount of text sent for long agreements. Use the [sample agreement](data/sample_contract.txt) when testing with non-sensitive data.

## A payment clause from input to export

Clause 2 in the sample contains two obligations. The first sets a payment deadline. The second sets interest on late payments.

> 2. Fees and Payment. Customer shall pay all invoiced amounts within 15 days of receipt. Late payments shall accrue interest at 2% per month.

The following is an illustrative successful run. Gemini's choice of excerpt and wording can vary.

| Stage | Result for the payment deadline |
| --- | --- |
| Analyze | The analyzer identifies `R6_PAYMENT_TERMS`, quotes the first sentence after the heading, and extracts `payment_net_days = 15`. |
| Check | Python finds the quote in the source. Fifteen days falls below the 30-day minimum, so the check returns `DEVIATION` and requests a redline. |
| Draft | The redliner proposes “Customer shall pay all invoiced amounts within 30 days of receipt.” |
| Apply and verify | Python substitutes the sentence in a temporary copy. The verifier compares both clauses, including the unchanged interest sentence. |
| Decide | If verification passes, Python assigns `AUTO_SUGGEST`. The finding still has `user_action = pending`. |
| Export | Accepting this change replaces the deadline in the clean contract when all blockers are resolved. Rejecting it leaves the 15-day deadline intact. |

A clean first attempt takes three model calls for this single-finding example. The verifier could flag a proposal that added “undisputed” before “invoiced amounts” because the payment rule only calls for changing the deadline.

## Review pipeline

[run_pipeline](src/pipeline.py) runs synchronously. It processes clauses in document order and handles each extracted fact before advancing. One clause can generate several findings. For example, the sample's first clause combines automatic renewal and termination for convenience.

```mermaid
flowchart TD
    Input["Paste, upload, or sample"] --> Text["Editable contract text"]
    Text --> Key{"Key available in UI?"}
    Key -->|No| Config["Show configuration error"]
    Key -->|Yes| Valid{"Single contract or snippet?"}
    Valid -->|No| Invalid["Return validation error with zero calls"]
    Valid -->|Yes| Split["1. Separate preamble and clauses"]
    Split --> Next{"Another clause?"}
    Next -->|Yes| Analyze["2. Retrieve rules and extract facts"]
    Analyze -->|Exception| Error["Record ERROR finding for human review"]
    Error --> Next
    Analyze -->|Success| Fact{"Another fact?"}
    Fact -->|Yes| Check["3. Check evidence and rule in Python"]
    Check --> Draft{"Redline needed?"}
    Draft -->|Yes| Revise["4. Draft and apply to a copy"]
    Revise --> Audit["5. Verify or record application failure"]
    Audit --> Decide["Assign decision and record finding"]
    Draft -->|No| Decide
    Decide --> Fact
    Fact -->|No| Summary["Report clause outcome"]
    Summary --> Next
    Next -->|No| Result["Return PipelineResult to Streamlit"]
```

### Before the first model call

1. **Extract text.** [report.py](src/report.py) reads DOCX paragraphs from `word/document.xml` and uses pypdf for text PDFs, with cleanup for repeated headers and footers. Encrypted, unreadable, and image-only PDFs produce an error. OCR is unavailable. The UI decodes TXT as UTF-8 with replacement for invalid bytes. Review the editable text because the pipeline works from extracted text and loses original page layout.
2. **Validate.** [input_validator.py](src/input_validator.py) rejects empty input and looks for repeated titles, repeated party introductions, or numbering that returns to 1 after reaching at least 2. It requires a recognized title, party introduction, or at least two contractual signal matches. These are heuristics. A document with independent numbering in appendices can trigger the multiple-agreement check.
3. **Segment.** [segmenter.py](src/segmenter.py) recognizes headings such as `1.`, `2)`, and `Section 3.1.`. Text before the first heading becomes the preamble. When there are no recognized headings, blank-line-separated paragraphs become synthetic numbered clauses. The UI previews segmentation for progress rows. The pipeline repeats validation and segmentation so direct Python callers get the same checks.

### Progress and completion

The pipeline appends messages to `step_logs` and invokes the UI's `on_progress(step, message)` callback. The UI updates a row per clause and advances the bar on `Clause Done`. The row summarizes the highest-priority outcome in this order — failure, human review, suggested fix, compliant, then no rule. The results screen counts individual findings, so its total can exceed the number of progress rows.

## How the three Gemini roles work

The roles are separate prompts sent through one [GeminiService](src/gemini_client.py) instance per review. They share the configured model. Python controls the call order and passes information explicitly. A separate verification request provides a second assessment from the same model, with no guarantee of independent judgment.

| Role | Inputs | Output and responsibility |
| --- | --- | --- |
| [Analyzer](src/analyzer.py) · temperature 0.0 | Candidate rules, full contract, target clause | Returns a list of facts with rule IDs, source quotes, numeric or categorical values, and ambiguity or risk notes. Python converts these into `ExtractedFact` objects. |
| [Redliner](src/redliner.py) · temperature 0.1 | Original clause, target excerpt, rule text, deviation reason, previous feedback if any | Returns `original_excerpt` and `proposed_redline`. The prompt asks for a minimal replacement that preserves unrelated rights and scope. |
| [Verifier](src/verifier.py) · temperature 0.0 | Original and resulting clauses, original excerpt, replacement, rule | Returns `passed`, `notes`, `added_terms`, `removed_terms`, and `narrowed_scope`. It checks for unintended changes and leftover contradictions. |

[playbook.py](src/playbook.py) caches [playbook.json](data/playbook.json) in the Python process. It scores rules using substring matches for tokens longer than two characters from the clause title and text. It returns positive matches in descending score order and falls back to all rules when none score. Python runs this lookup before the analyzer request. Gemini receives the candidates as JSON with automatic tool calling disabled.

```mermaid
sequenceDiagram
    participant P as Pipeline
    participant A as Analyzer
    participant L as Local playbook
    participant G as Gemini via client
    participant C as Python checker
    participant R as Redliner
    participant V as Verifier
    P->>A: Clause and full contract
    A->>L: Look up candidate rules
    L-->>A: Ranked rules
    A->>G: Extract facts with evidence
    G-->>A: JSON findings
    A-->>P: Structured facts
    loop Each fact
        P->>C: Check rule and quote against source
        C-->>P: CheckResult
        opt Redline needed
            loop Up to two drafts until passed or API error
                P->>R: Original clause, rule and any feedback
                R->>G: Request minimal replacement
                G-->>R: Excerpt and replacement
                R-->>P: Proposed edit
                P->>P: Apply edit to original clause copy
                alt Excerpt found and replacement present
                    P->>V: Compare original and resulting text
                    V->>G: Audit scope and contradictions
                    G-->>V: Verdict and term lists
                    V-->>P: Verdict after local checks
                else Application failed
                    P->>P: Record failure as feedback
                end
            end
        end
        P->>C: Assign decision using check and verification
        C-->>P: Decision
        P->>P: Append finding
    end
```

**Why apply the edit twice?** During verification, `apply_redline_to_clause` replaces the first exact match or the first whitespace-normalized match. This gives the verifier a complete candidate clause. During export, Python resolves all approved edits against the original text again, requiring unique matches and checking for conflicts between findings.

The verifier filters claimed removals and scope reductions by checking for the terms in the resulting text, ignoring case and repeated whitespace. If a failed verdict listed removals or narrowing and all disappear after filtering, with no additions, Python can change the verdict to a pass. This checks textual presence only. The meaning of a retained phrase can still change.

A failed application or verification supplies feedback for **one additional draft**. A `GeminiError` during drafting or verification ends that loop and routes the finding to human review. Request retries have a separate budget described under [runtime](#runtime-and-troubleshooting).

## How Python assigns a decision

[checker.py](src/checker.py) checks the facts Gemini supplied. It verifies that an evidence quote occurs in the clause after whitespace normalization, preserving case. Finding a quote establishes that the words occur in the source. Python still depends on the analyzer to interpret the words and extract the correct values.

### Implemented playbook checks

These branches describe the current code. An explicit analyzer ambiguity flag generally sends a finding directly to human review without drafting. Governing law uses its own classification path.

| Rule | Condition for a compliant check | Other paths |
| --- | --- | --- |
| R1 · Liability cap | Exactly 12 months of fees | Above 12 requests a change. Below 12 or an indeterminate cap requests drafting and forces human review. |
| R2 · Termination for convenience | At least 30 days of notice | Shorter notice requests a change. Missing days also force human review. |
| R3 · Auto-renewal | At least 30 days of non-renewal notice and no explicit penalty detected | Short notice or a penalty requests a change. Missing days force human review. An unknown penalty flag alone does not trigger a deviation. |
| R4 · Data ownership | Customer owns the data and broad vendor use is not flagged | Other or unclear ownership, or broad vendor use, requests a change. |
| R5 · Indemnification | Mutual obligations | One-sided or uncertain obligations request drafting and force human review. |
| R6 · Payment | Net 30 or longer | Shorter payment periods request a change. Missing days also force human review. |
| R7 · Governing law | Classified as customer or neutral | A named jurisdiction with unresolved alignment requires review without drafting. Vendor or unspecified jurisdiction requests drafting with `[CHOOSE_JURISDICTION]` and forces human review. |

### Decision precedence

```mermaid
flowchart TD
    A{"Processing error?"} -->|Yes| H["HUMAN_REVIEW"]
    A -->|No| B{"NO_RULE status?"}
    B -->|Yes| N["NO_RULE"]
    B -->|No| C{"Forced review or ambiguous?"}
    C -->|Yes| H
    C -->|No| D{"Source quote verified?"}
    D -->|No| H
    D -->|Yes| E{"Compliant?"}
    E -->|Yes| OK["COMPLIANT"]
    E -->|No| F{"Deviation and verification passed?"}
    F -->|Yes| S["AUTO_SUGGEST"]
    F -->|No| H
```

- **HUMAN_REVIEW** can include a verified draft. For example, a six-month liability cap requires a commercial decision even when the proposed 12-month replacement passes verification.
- **AUTO_SUGGEST** means the proposed wording passed the applicable checks. The reviewer still decides whether to use it.
- **NO_RULE** means the finding has no applicable rule. The analyzer also uses this fallback for empty or unusable structured findings. Review the accompanying note before relying on it.
- **COMPLIANT** applies to a particular rule and extracted fact. Other findings on the same clause may require changes.

Unknown rule IDs become ambiguous findings. Severity (`escalate` or `negotiate`) is separate from the decision. For example, a compliant data ownership finding can still have `escalate` severity.

## Data model and lifetime

[models.py](src/models.py) defines the Python dataclasses. The two working objects, `ExtractedFact` and `CheckResult`, feed a finding. The result stores selected fields from them.

```mermaid
classDiagram
    class PipelineResult {
        str model_name
        str preamble
        list clauses
        list findings
        list step_logs
        int api_calls
        str validation_error
    }
    class Clause {
        str clause_id
        str number
        str title
        str text
    }
    class ExtractedFact {
        str rule_id
        str exact_quote
        bool is_ambiguous
    }
    class CheckResult {
        str status
        str reason
        bool quote_verified
        bool needs_redline
        bool force_human_review
    }
    class Finding {
        str finding_id
        str clause_number
        str rule_id
        str decision
        str original_excerpt
        str proposed_redline
        str user_action
        str edited_redline
    }
    PipelineResult "1" *-- "0..*" Clause : contains
    PipelineResult "1" *-- "0..*" Finding : contains
    Clause ..> ExtractedFact : analyzed into
    ExtractedFact ..> CheckResult : checked into
    CheckResult ..> Finding : informs
    Finding ..> Clause : references source
```

Streamlit keeps the current `PipelineResult` in `st.session_state["pipeline_result"]`. Each finding has a run-local ID such as `F1`, a copy of the source clause, evidence, severity, verification notes, retry count, and reviewer action. Filtering the display leaves the full result intact. A new successful review replaces the result and clears prior edit widgets and the jurisdiction choice. Download any needed records before the session ends.

## Reviewer actions and exports

[contract_ui.py](contract_ui.py) updates the stored finding through `_set_action`. Accepting changed text records an edit. A failed verification disables acceptance of the unchanged proposal. The reviewer can supply different wording or reject the change. Manually edited wording does **not** receive another Gemini verification pass.

```mermaid
flowchart TD
    Result["Current review"] --> Internal["Internal review PDF"]
    Result --> JSON["JSON findings"]
    Result --> Review{"Reviewer action"}
    Review -->|Accept proposal| Proposed["Use proposed wording"]
    Review -->|Save edit| Edited["Use reviewer wording"]
    Review -->|Reject or acknowledge without a change| Keep["Keep source text"]
    Review -->|Pending actionable finding| Block["Show blockers"]
    Proposed --> Check["Resolve edits against original clauses"]
    Edited --> Check
    Keep --> Check
    Check --> Safe{"All export checks pass?"}
    Safe -->|No| Block
    Block --> Review
    Safe -->|Yes| Clean["Clean contract PDF"]
```

| Download | Contents | Availability |
| --- | --- | --- |
| Internal review PDF | Review summary and finding details for internal use | Available with review results, including unresolved findings |
| JSON | Model name, clause count, API call count, and serialized findings including source text and actions | Available with results. It omits the full step log and separate preamble. |
| Clean contract PDF | Rebuilt contract text with accepted or edited changes, formatted using ReportLab | Enabled after all clean export blockers are cleared |

[report.py](src/report.py) uses `_prepare_contract` for both preview checks and final assembly.

1. Flag unresolved actionable findings, including pending human reviews, suggestions, or proposals. Pending compliant and uncovered findings without proposals do not block export.
2. Choose the accepted proposal or saved edit. Rejecting a finding leaves its source wording intact. An accepted human-review item with no proposed text can also leave the source unchanged.
3. Locate each excerpt uniquely in its original clause, allowing whitespace differences. Protect the numbering and heading. Flag missing, ambiguous, or overlapping matches.
4. Apply edits from the highest character offset to the lowest so earlier source positions stay valid.
5. Substitute the reviewer-provided jurisdiction and check for remaining placeholders, change marks, and recognizable review annotations in the preamble and clauses.

The clean PDF is regenerated from text. Original DOCX styling, PDF layout, and tracked changes are outside the export model. Clearing the blockers allows document assembly. A reviewer should still read the combined changes because each proposed edit was verified separately.

## Runtime and troubleshooting

```mermaid
flowchart LR
    Local["Local Streamlit CLI"] --> App["app.py"]
    Hosted["Vercel ASGI entry"] --> App
    App --> UI["contract_ui.py"]
    UI --> Pipeline["run_pipeline"]
    Config["Environment, local .env or Streamlit secrets"] --> Client["GeminiService"]
    Pipeline --> Client
    Client -->|Outbound HTTPS| API["Gemini API"]
    Pipeline -->|Result| Session["Streamlit session memory"]
    Session --> UI
```

### Configuration and startup

From the repository root, use a Python environment with [requirements.txt](requirements.txt) installed.

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m streamlit run app.py --server.address 127.0.0.1 --server.port 8502
```

- [config.py](src/config.py) checks environment variables first, then the local `.env` file, then Streamlit secrets. It recognizes `GEMINI_API_KEY` and `GOOGLE_API_KEY`. A direct pipeline caller can supply an explicit key. Keep credentials out of source control and reports.
- `GEMINI_MODEL` overrides the default `gemini-3.5-flash-lite` at module import. Restart the process after changing the model or cached playbook.
- For Vercel, the [deployment instructions](README.md) use the repository root, the project environment key, and Fluid Compute. Set the key for the environment being tested and redeploy after configuration changes. Restrict access before uploading private documents.
- The runtime needs outbound access to Gemini. The local server can return a healthy page while its Python process cannot open an outbound socket.

### Call count, latency, and retries

For a successful first pass with **C** clauses and **D** drafted findings, expect **C + 2D** calls when every edit applies and passes verification. Each additional draft can add one drafting call and one verification call. Application failures skip the verifier. `api_calls` counts attempts made by the wrapper, including retries. It cannot measure retries internal to the SDK.

[gemini_client.py](src/gemini_client.py) spaces request starts by at least 4.2 seconds per service instance. For example, 29 attempts require at least 117.6 seconds between the first and last starts before any extra delays. Concurrent sessions each have their own pacing and may share a project quota.

| Failure | Current behavior | What to inspect |
| --- | --- | --- |
| Missing API key | UI stops before review | Key source and active deployment environment |
| Rate limit, transient server error, or recognized timeout | Up to four wrapper retries after the first attempt, with backoff and jitter | Provider quota, service availability, and runtime logs. The generic retry banner does not identify the cause. |
| Invalid model response | Client attempts JSON parsing, including fenced or embedded JSON, then raises a parsing error if unsuccessful | Technical details and the affected stage |
| Analysis exception | Creates an `ERROR` finding with `HUMAN_REVIEW` and continues to the next clause | Repeated identical errors may indicate a shared service failure |
| Windows socket error 10013 | The local process could not make the connection. Analysis can fail for every clause. | Check the launch environment's network permissions. In this workspace, the network-enabled local run on port 8502 succeeded. The port itself does not grant network access. |
| Review disappears or disconnects | Session state may be lost | Hosting runtime limits, server restarts, and connection logs |

The current wrapper does not set its own request timeout. Its retry limit applies per model request, so a long review can spend substantial time retrying. The UI's **Technical details** section groups pipeline messages by clause. Treat logs, internal reports, and JSON as potentially sensitive because they can include contract content or provider errors.

## Testing and extending the system

Run the local tests without calling Gemini.

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

[Checker tests](tests/test_checker.py) cover rule boundaries and decision routing. [Document tests](tests/test_pdf.py) cover extraction, editing, and export safeguards. A passing offline suite cannot establish whether a deployed model is reachable or whether it will extract a particular fact correctly.

When adding a rule, trace these dependencies in order.

1. Add its ID, description, keywords, and severity to [playbook.json](data/playbook.json).
2. Extend [ExtractedFact](src/models.py) and the [analyzer prompt and parser](src/analyzer.py) for any new fact fields.
3. Implement the threshold, missing-value behavior, redline requirement, and forced-review cases in [checker.py](src/checker.py). Editing the JSON alone leaves Python without the new decision logic.
4. Update [drafting](src/redliner.py) and [verification](src/verifier.py) instructions where the rule requires special wording or scope preservation.
5. Test the boundary values, unknown facts, invalid evidence, and interactions with other edits in the same clause. Run a sample review and inspect the internal report, JSON, and clean PDF together.
