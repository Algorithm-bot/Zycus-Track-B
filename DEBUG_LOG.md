# Debug Log

Real failures encountered during build and live testing, and their fixes.

## 1. `python` Windows Store Alias & Multiple Python Installations
- **Failure:** Running `python --version` in PowerShell triggered the Microsoft Store alias (`Python was not found`), while `py` pointed to `Python 3.14.10` which did not have `google-genai` or `streamlit` installed.
- **Root Cause:** Packages were installed in `C:\Users\zycus\AppData\Local\Python\bin\python.exe` (Python 3.14.7).
- **Fix:** Ran all scripts, tests, and Streamlit commands with `C:\Users\zycus\AppData\Local\Python\bin\python.exe`.

## 2. `GEMINI_API_KEY` Placed in `.env` Not Picked Up
- **Failure:** `os.environ.get("GEMINI_API_KEY")` returned `None` when the key was stored in `.env` instead of persisted Windows environment variables.
- **Fix:** Added `_read_dotenv_key()` in `src/config.py` so `get_api_key()` checks `os.environ`, `.env`, and `st.secrets` in order (without extra dependencies).

## 3. `gemini-3.8-flash` Returned `503 UNAVAILABLE`
- **Failure:** Live model check against `gemini-3.8-flash` failed with:
  `503 UNAVAILABLE. This model is currently experiencing high demand.`
- **Fix:** Verified `gemini-3.5-flash-lite` succeeded on the free-tier key and set `DEFAULT_MODEL = "gemini-3.5-flash-lite"` in `src/config.py`, while keeping `gemini-3.8-flash` selectable in config/UI.

## 4. `429 RESOURCE_EXHAUSTED` (15 RPM Free-Tier Limit) on Clause 8
- **Failure:** First live end-to-end run failed on Clause 8 (`General`) with:
  `429 RESOURCE_EXHAUSTED ... limit: 15, model: gemini-3.5-flash-lite, GenerateRequestsPerMinutePerProjectPerModel-FreeTier`.
- **Root Cause:** Passing `lookup_playbook_rules` via Gemini Automatic Function Calling (AFC) triggered 2+ HTTP round-trips per clause (29 logical calls, ~37+ HTTP requests in ~103s), exceeding 15 RPM.
- **Fix:**
  1. Invoked `lookup_playbook_rules(clause.title + " " + clause.text)` in Python per clause in `src/analyzer.py` and passed the retrieved candidate rules directly to Gemini with `response_mime_type="application/json"` (also eliminating the SDK's AFC warning).
  2. Added client-side pacing (`min_interval_sec = 4.2`) and a longer 429 retry backoff window (up to 65s) in `src/gemini_client.py`.
- **Verification:** Re-ran the full live pipeline on `data/sample_contract.txt`; all 8 clauses and 9 findings completed in 2m30s with 27 API calls and 0 errors.

## 5. Empty `proposed_redline` on Clause 4 (`R5_INDEMNIFICATION`)
- **Failure:** In the first live run, Clause 4 returned an empty `proposed_redline`, causing Step 5 (`verify_redline`) to fail (`Proposed redline was empty`) even after 1 retry.
- **Root Cause:** `src/redliner.py` only handled `dict` responses and a single key (`proposed_redline`), discarding list-wrapped JSON `[{"proposed_redline": ...}]` or alternate keys.
- **Fix:** Updated `src/redliner.py` to unwrap single-element lists and check fallback keys (`proposed_redline`, `redline`, `replacement`).
- **Verification:** In the second live run, Clause 4 produced a complete mutual indemnification redline that passed Step 5 verification on the first attempt (`retries=0`).
