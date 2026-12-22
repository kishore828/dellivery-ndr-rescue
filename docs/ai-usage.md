# AI usage log

What AI tools were used while building this project, what was verified, and
what a reviewer should check themselves.

## Where AI assisted

1. **Scaffold generation.** Initial boilerplate for FastAPI routes, SQLAlchemy
   models and the Alembic environment was drafted with AI assistance, then
   hand-adjusted (naming, constraints, indexes).
2. **Regex drafting for multilingual NLU.** Candidate keyword/regex lists for
   Hindi/Hinglish/Tamil phrases were suggested by AI and then **verified against
   the actual 300-conversation dataset** — several suggestions failed (Tamil
   `\b` boundary behavior, missing Roman "kal", a missing `re.I` flag) and were
   corrected by debugging against real samples, not by trusting the draft.
3. **Test enumeration.** The failure-mode checklist (429, 5xx, lost responses,
   duplicate NDRs, concurrent confirms) follows the problem statement; AI helped
   turn it into pytest structure quickly. Every test was then actually run and
   several *failed* initially (see walkthrough §4) — the failures were fixed in
   the product code, not by weakening assertions.
4. **Documentation phrasing.** Docs were drafted with AI assistance from the
   real artifacts (probe results, eval JSON, commit history).

## What was verified mechanically

- **Unit & Integration Suite (`pytest tests/unit tests/integration -q`):** **117 passed, 0 skipped** (deterministic fixed-clock Sunday rule test, PII HTTP payload interception, STOP precedence, idempotency, PostgreSQL URL normalization, restart persistence, and isolated evaluator demo sandbox).
- **Live TMS Sandbox E2E (`pytest tests/e2e -m live -q`):** **5 passed**, exercising fresh sandbox tenants, Hindi address serviceability, Tamil prepaid + STOP, and customer `/chat` demo.
- **Evaluation Harness & External Judge HTTP Verification:** Recorded in [eval-results.json](eval-results.json) and rendered into [eval-report.md](eval-report.md) (`300/300` original local/live, `160/160` hidden dev local/Groq, `59/60` untuned holdout, and `5/5` external `verify_judge_http.py` against `https://dellivery-ndr-rescue-1fk7.onrender.com`).
- **Deployment & Security Audits:** Verified live Render + Supabase PostgreSQL 17.12 (`/healthz`, `/favicon.ico`, Playwright 0-error / 0-overflow desktop & mobile UI, and `gitleaks` credential scan).

## What the candidate must review personally before presenting

- Read `app/tms/actions.py` end-to-end and be ready to explain the retry /
  reconcile loop, including why the retry never mints a new key.
- Read `app/conversation/orchestrator.py` and trace one full English reschedule
  conversation and one STOP flow, state by state.
- Run the harness locally (`python scripts/eval_harness.py --mode local
  --limit 50`) and inspect a few scored cases in `docs/eval-results.json`.
- Understand the NLU regexes well enough to add one new Hinglish synonym and
  re-run the smoke test (`scripts/nlu_smoke.py`).
- Re-run `pytest tests/unit tests/integration -q` after any change.

## Honest limitations of AI-assisted work

- No work was claimed that was not executed and verified in this environment.
- Numbers quoted in docs come from run artifacts; where something is an
  assumption (messaging cost, reminder timing, USD/INR), it is labelled as one.
- The commit history reflects real incremental commits made during
  implementation in this workspace.
