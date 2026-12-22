# AI usage log

Transparent summary of where AI tooling assisted during development, what was
changed and verified deterministically, and empirical test/evaluation checks.

## Where AI assisted

1. **Scaffold generation.** Initial boilerplate for FastAPI routes, SQLAlchemy
   models, and the Alembic environment was drafted with AI assistance, then
   refined for production database normalization, uniqueness constraints, and
   tenant isolation.
2. **Regex drafting for multilingual NLU.** Candidate keyword/regex lists for
   Hindi, Hinglish, and Tamil phrases were drafted with AI assistance and
   verified against the 300-conversation dataset and the 220-conversation hidden
   and holdout benchmarks — defects such as Tamil virama `\b` boundary behavior,
   negated date-correction precedence, and generalization gaps were fixed in
   code and regression tests.
3. **Test & benchmark expansion.** Failure-mode integration tests (429 rate
   limits, 5xx retries, lost-response reconciliation, concurrent confirms,
   STOP-before-takeover precedence, PII payload interception, restart recovery)
   and adversarial evaluation cases were authored, executed, and debugged
   against real code behavior.
4. **Documentation synthesis.** Architecture diagrams, metrics definitions, and
   deployment runbooks were generated from repository artifacts (`models.py`,
   `states.py`, `eval-results.json`, git history).

## What was verified mechanically

- **Unit & Integration Suite (`pytest tests/unit tests/integration -q`):** **117 passed, 0 skipped** (deterministic fixed-clock Sunday rule test, PII HTTP payload interception, STOP precedence, idempotency, PostgreSQL URL normalization, restart persistence, and isolated evaluator demo sandbox).
- **Live TMS Sandbox E2E (`pytest tests/e2e -m live -q`):** **5 passed**, exercising fresh sandbox tenants, Hindi address serviceability, Tamil prepaid + STOP, and customer `/chat` demo.
- **Evaluation Harness & External Judge HTTP Verification:** Recorded in [eval-results.json](eval-results.json) and rendered into [eval-report.md](eval-report.md) (`300/300` original local/live, `160/160` hidden dev local/Groq, `59/60` untuned holdout, and `5/5` external `verify_judge_http.py` against `https://dellivery-ndr-rescue-1fk7.onrender.com`).
- **Deployment & Security Audits:** Verified live Render + Supabase PostgreSQL 17.12 (`/healthz`, `/favicon.ico`, Playwright 0-error / 0-overflow desktop & mobile UI, and `gitleaks` credential scan).

## Honest boundaries

- Numbers reported in documentation reflect actual recorded runs; where runtime
  assumptions apply (per-message SMS/WhatsApp rate, default reminder timings,
  USD/INR conversion), they are documented in [metrics.md](metrics.md).
- Commit history preserves genuine incremental engineering changes across
  development and verification.
