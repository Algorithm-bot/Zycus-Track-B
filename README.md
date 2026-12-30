# Zycus Contract Review

A Streamlit app that helps procurement teams review vendor contracts from Zycus's perspective as the customer. It checks clauses against seven procurement rules, highlights proposed wording changes, and lets a reviewer decide what goes into the client copy.

**Gemini extracts facts and drafts changes. Python checks the rules and assigns each finding a status. The reviewer controls the final wording.**

## Try the sample contract

After [running the app locally](#run-locally), open **Contract input → Sample → Review sample contract**. The [sample agreement](data/sample_contract.txt) has eight clauses. Three are especially useful for evaluating the app.

| Clause | What to look for |
| --- | --- |
| 2. Fees and Payment | The vendor requires payment within 15 days. The playbook requires at least 30. Accept or edit the payment change and check that the separate late-interest sentence stays intact. |
| 3. Limitation of Liability | The three-month cap falls below the 12-month maximum but may leave Zycus underprotected. The checker routes it to a person for review. |
| 6. Governing Law | The vendor chooses its home jurisdiction. If you accept a change containing `[CHOOSE_JURISDICTION]`, enter the agreed jurisdiction before downloading the client PDF. |

## Features

- Read the [seven playbook rules](data/playbook.json) at the top of the app. They cover liability, termination, auto-renewal, data ownership, indemnification, payment, and governing law.
- Paste text or upload a TXT, DOCX, or text-based PDF. Scanned PDFs require OCR before upload.
- Follow progress by clause, filter findings by status, and compare the original and proposed wording with word-level highlights.
- Accept, edit, or reject each proposal. Preview the revised contract before downloading it.

## How the review works

The [Python pipeline](src/pipeline.py) runs five steps.

| Step | Implementation |
| --- | --- |
| 1. [Segment](src/segmenter.py) | Separate the preamble and numbered clauses while preserving their order. |
| 2. [Analyze](src/analyzer.py) | Ask Gemini for relevant rules, supporting quotes, and structured facts such as notice periods. |
| 3. [Check](src/checker.py) | Verify quotes against the source and compare extracted facts with the playbook thresholds in Python. |
| 4. [Redline](src/redliner.py) | Ask Gemini for replacement wording targeted at the affected excerpt. |
| 5. [Verify](src/verifier.py) | Check the revised clause in a separate Gemini call. If verification fails, retry once with feedback. |

A verified change can become a **Suggested fix**. Ambiguity, failed checks, and business decisions go to **Needs your review**. **Compliant** means the applicable rule passed. **No rule** means the playbook does not cover the clause.

## Downloads

The [export code](src/report.py) produces three files.

- **Internal review report (PDF)** includes findings, reasons, verification results, and reviewer decisions.
- **Contract to send (PDF)** applies accepted changes and saved edits to the original text. Rejected changes retain the original wording. The PDF excludes review notes.
- **JSON** contains structured findings for further analysis.

The client PDF stays locked while decisions or placeholders remain unresolved. The app also blocks overlapping edits and changes that cannot be matched to a unique source passage.

## Run locally

Use Python and a Gemini API key. From the repository root, install the dependencies.

```bash
python -m pip install -r requirements.txt
```

Create a local `.env` file containing `GEMINI_API_KEY=your_key`. Keep it private. The app sends clause text to Gemini, so use the sample agreement when evaluating the project.

```bash
python -m streamlit run app.py
```

## Tests

Run the [test suite](tests) without a Gemini API key.

```bash
python -m unittest discover -s tests -v
```

The tests cover rule boundaries, decision routing, PDF extraction, partial-clause edits, and safeguards for the client PDF.

## Deploy on Vercel

Import the repository root with both [app.py](app.py) and [contract_ui.py](contract_ui.py). Set `GEMINI_API_KEY` in the project environment, enable Fluid Compute, and deploy. Restrict access before uploading private contracts.

Review decisions live in session memory. Download your results before the session expires.
