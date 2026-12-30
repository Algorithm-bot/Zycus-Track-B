# Zycus Contract Redlining Agent (Track B)

A 5-step contract redlining agent built with Python, Streamlit, and the Google GenAI SDK (`google-genai`), representing **Zycus (Customer)** against a 7-rule procurement playbook.

## Architecture (5 Visible Steps)

1. **Segment (`src/segmenter.py`)** — Splits any contract into preamble + numbered clauses using general structural regexes (no hardcoded clause numbers or sample wording).
2. **Analyze (`src/analyzer.py`)** — Calls `lookup_playbook_rules` (`src/playbook.py`) for each clause and uses Gemini (`gemini-3.5-flash-lite` by default) to extract structured facts and an **exact verbatim quote** from the clause.
3. **Check (`src/checker.py`)** — Pure Python deterministic checks (never LLM math):
   - Verifies quotes appear word-for-word in the clause.
   - Enforces numeric thresholds (`>= 30` days for termination/auto-renewal/payment).
   - **Liability cap trap:** `== 12` months is `COMPLIANT`, `> 12` months is a `DEVIATION`, and `< 12` months routes to `HUMAN_REVIEW` (literally under the 12-month max, but under-protects Zycus as Customer).
   - **Jurisdiction trap:** Never invents a jurisdiction; uses `[CHOOSE_JURISDICTION]` and routes to `HUMAN_REVIEW`.
4. **Redline (`src/redliner.py`)** — Proposes minimal-diff replacement language for deviations.
5. **Verify (`src/verifier.py`)** — Separate Gemini call checks each redline against the rule and scans for newly introduced risks. Retries once on failure, then routes to `HUMAN_REVIEW`.

### Decision Logic (Code-Controlled)
- `AUTO_SUGGEST`: Clear rule, verbatim quote verified, redline passed verification.
- `HUMAN_REVIEW`: Ambiguous clause/rule, failed verification after retry, business choice needed (e.g., `< 12` month cap or jurisdiction selection), unverified quote, or API/parse error.
- `NO_RULE`: No playbook rule applies; surfaces any noticed risk and never marks as approved.
- `COMPLIANT`: Applicable rule is clearly met.

## Local Setup & Run

```bash
pip install -r requirements.txt
```

Set your Gemini API key using any of:
- Environment variable: `GEMINI_API_KEY=your_key`
- `.env` file in project root: `GEMINI_API_KEY=your_key`
- `.streamlit/secrets.toml`: `GEMINI_API_KEY = "your_key"`

Run the Streamlit app:
```bash
streamlit run app.py
```

Run unit tests (boundary cases `29/30/31` days, `11/12/13` month liability caps, quote verification, and decision routing):
```bash
python -m unittest discover -s tests -v
```

## Vercel deployment

Deploy the repository root with Vercel's Python runtime. Keep both `app.py` and
`contract_ui.py` in the deployment. Vercel imports `app:app` and Streamlit runs
`contract_ui.py` for each session. Leave the build and output settings at their defaults.

Set `GEMINI_API_KEY` in the project's environment variables and enable Fluid
compute for WebSockets. Redeploy after changing these settings. Restrict access
before uploading private contracts. Review decisions live in session memory
and can be lost if a connection reaches the function timeout or reconnects to
another instance.

## Configuration
- Set the `GEMINI_MODEL` environment variable to change the default model (`gemini-3.5-flash-lite`).
- Rate-limit pacing (`4.2s` interval) and exponential backoff in `src/gemini_client.py` keep runs within the free-tier 15 RPM limit.

## Deploy to Streamlit Community Cloud

1. Push this repository to GitHub (`.env` and `.streamlit/secrets.toml` are excluded via `.gitignore`).
2. Go to [share.streamlit.io](https://share.streamlit.io) and click **New app**.
3. Select your GitHub repo, branch, and set **Main file path** to `app.py`.
4. Open **Advanced settings -> Secrets** and add:
   ```toml
   GEMINI_API_KEY = "your-gemini-api-key"
   ```
5. Click **Deploy**.
