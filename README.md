# Zycus Contract Review

Paste a vendor contract or upload a PDF, DOCX, or TXT file. The app uses Gemini to check clauses against the Zycus procurement playbook. You can accept, edit, or reject each suggested change.

## Run locally

1. Install dependencies with `python -m pip install -r requirements.txt`.
2. Create a `.env` file in the project root and add `GEMINI_API_KEY=your_key`. Keep this file private.
3. Start the app with `python -m streamlit run app.py`.

## Downloads

- **Internal review report (PDF)** includes findings, reasons, and review decisions.
- **Contract to send (PDF)** applies accepted changes and saved edits. Rejected changes keep the original wording.
- **JSON** contains the review data.

Resolve pending items and placeholders, then preview the contract before downloading the client PDF.

## Deploy on Vercel

1. Import the repository root with both `app.py` and `contract_ui.py`.
2. Set `GEMINI_API_KEY` in the project environment variables and enable Fluid Compute.
3. Deploy and restrict access before uploading private contracts.

A session timeout can erase review decisions. Download your results when you finish.

## Run tests

```bash
python -m unittest discover -s tests
```
