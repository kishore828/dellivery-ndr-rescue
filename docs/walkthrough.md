# Walkthrough — Candidate Implementation & Defense Guide

This guide is grounded strictly in the repository implementation and verified
runs so you can present every module, design trade-off, bug fix, and incident
response clearly during review.

---

## 1. File-by-File Responsibilities

| File | Responsibility |
| --- | --- |
| `backend/app/main.py` | FastAPI factory, CORS, `/healthz`, `/readyz`, `/favicon.ico`, static SPA serving (`/`, `/chat`, `/ops`), startup schema guard, scheduler start. |
| `backend/app/config.py` | `Settings`, `normalize_database_url()` (`postgres://`/`postgresql://`/`postgresql+psycopg2://` -> `postgresql+psycopg://`), production startup secret enforcement. |
| `backend/app/db.py` | SQLAlchemy engine (`_make_engine`), WAL pragmas for SQLite, `pool_pre_ping` for Postgres, `session_scope()`, `get_db()`, `ping()`. |
| `backend/app/models.py` | 13 SQLAlchemy models (`Tenant`, `Brand`, `Shipment`, `NdrEvent`, `Conversation`, `Message`, `TimelineEvent`, `ActionExecution`, `ReminderJob`, `OptOut`, `AiUsage`, `EvaluationResult`, `PollCursor`). |
| `backend/app/services.py` | Tenant encryption/hashing, thread-safe `client_for_key`, `get_or_create_default_tenant`, `get_or_create_judge_tenant`, isolated `get_or_create_eval_demo_tenant` + synthetic demo seeding, `seed_brands`. |
| `backend/app/ingest/poller.py` | `process_ndr_payload`, `poll_tenant` (paginates every page of `/v1/ndr`), `NdrEvent` dedup via unique `(tenant_id, ndr_id)`. |
| `backend/app/tms/client.py` | `TmsClient` (per-thread `httpx.Client`, hashed `kid` logs, `max_retries=5`, `Retry-After` on 429, exponential backoff with jitter on 5xx/timeout). |
| `backend/app/tms/ratelimit.py` | `RateLimiterRegistry` enforcing 30 req/min per TMS key across threads and worker processes via `fcntl.flock`. |
| `backend/app/tms/actions.py` | Deterministic SHA-256 `idempotency_key_for`, `ActionExecution` unique claim guard, `_reconcile()` (checks date/slot/address/landmark/city/payment/opt-out), `reconcile_pending_actions()`. |
| `backend/app/conversation/states.py` | 11 conversation states and `can_transition()` guard table (`OPTED_OUT` always reachable). |
| `backend/app/conversation/nlu.py` | Multilingual deterministic NLU (`en`, `hi`, `hinglish`, `ta` + Tanglish), priority-based date extraction, negation awareness, generalized STOP/opt-out regexes (`_STOP_SEMANTIC_RE`) + false-positive guards. |
| `backend/app/conversation/llm.py` | Pluggable Groq/Gemini/OpenAI-compatible/z-ai NLU refinement returning Pydantic-validated `LlmSuggestion`, latency & token-cost tracking (`ai_usage`). |
| `backend/app/conversation/rules.py` | IST clock (`ist_now`/`ist_today`), `today..+3d` clamping, Sunday rejection before window check, passed-slot cutoffs (`12:00`/`17:00`/`21:00`), 6-digit pincode + cached live serviceability check. |
| `backend/app/conversation/replies.py` | Deterministic multilingual reply templates across all states, errors, no-discount/refund promises, and TMS-issued payment links. |
| `backend/app/conversation/orchestrator.py` | Core state machine (`handle_customer_message`, `_handle_locked`), STOP guard before takeover, hybrid LLM invocation + PII gate, reminder/escalation job scheduling, takeover/manual/release. |
| `backend/app/safety/masking.py` | `mask_for_ai_with_check`, `is_safe_for_external_ai`, typed redaction (`[NAME]`, `[PHONE]`, `[FLAT]`, `[ADDRESS]`, `[LANDMARK]`, `[CITY]`, `[PINCODE]`, `[ID]`), log/payload scrubbing, `hash_phone`. |
| `backend/app/ops/analytics.py` | Real SQL `overview()` and `analytics()` using `distinct(shipment_id)` denominators so pending <= total NDRs. |
| `backend/app/api/routes_eval.py` | Exact judge endpoints (`POST /api/eval/conversations`, `POST /api/eval/conversations/{id}/messages`), synchronous TMS write-back, rate limits. |
| `backend/app/api/routes_ops.py` | Cookie HMAC auth (`/login`, `/demo-login`, `/logout`, `/session`), `/overview`, `/shipments`, `/conversations/{id}`, `/takeover`, `/manual`, `/release`, `/analytics`, `/brands`, strict `tenant_id` isolation. |
| `backend/app/api/routes_chat.py` | Customer chat demo endpoints (`/api/chat/demo`, `/{token}`, `/{token}/messages`). |
| `backend/app/api/routes_webhook.py` | `POST /api/webhooks/tms` ingestion webhook. |
| `backend/app/scheduler.py` | Background `_poll_loop` (45s), `_jobs_loop` (20s), `_bootstrap_once`. |
| `backend/app/static/{index,chat,ops}.html` | Responsive desktop/mobile UI including customer chat and 5-page Ops console with `Explore Demo Dashboard`. |
| `scripts/eval_harness.py` | Runs `original` (300), `hidden_dev` (160), and `holdout` (60) suites in `local`/`live`/LLM modes, preserves results in `docs/eval-results.json`, renders `docs/eval-report.md`. |
| `scripts/verify_judge_http.py` | External black-box HTTP verification against fresh TMS sandbox tenants (`--record`). |
| `scripts/pg_backup_migrate.py` | Transactional Postgres snapshot/pg_dump backup, Alembic migration, 13-table parity verification, and `--restore-only` rollback. |

---

## 2. End-to-End Request Flow

1. **Ingestion (`poller.py` / `routes_webhook.py`):** Webhook or 45s poll inserts `NdrEvent` (unique `(tenant_id, ndr_id)`). `_ensure_shipment` mirrors the TMS shipment and writes `NDR_RECEIVED`.
2. **Opening & Reminder (`orchestrator.open_conversation`):** Checks tenant-wide `is_opted_out_in_tenant` first; if clear, opens a `Conversation`, saves the opening message in the customer's language, schedules `ReminderJob(kind="reminder")` for `brand.reminder_after_min`.
3. **Customer Turn (`orchestrator.handle_customer_message` -> `_handle_locked`):**
   - Acquires per-conversation lock (`conv_lock`).
   - Checks STOP/opt-out **first** — even if `HUMAN_TAKEOVER`, `RESOLVED`, or `ESCALATED` (`_do_opt_out` commits local opt-out, cancels reminder jobs, then calls TMS `/opt-out`).
   - Skips AI replies if `HUMAN_TAKEOVER` or terminal state.
   - Runs `nlu.parse(text, context)`; invokes LLM (`llm.py`) when `_should_invoke_llm` fires **only if** `mask_for_ai_with_check()` returns `ai_safe=True`.
   - Validates dates/slots/pincode serviceability in `rules.py`, preserves partial slot/address context on invalid dates, and moves to `AWAITING_CONFIRMATION` (or straight to TMS write on explicit single-turn confirm).
4. **Synchronous TMS Write (`actions.execute_action`):** Claims unique `idempotency_key` -> acquires 30/min `fcntl.flock` rate slot -> `POST` to TMS -> retries 429/5xx/timeouts with same key -> reconciles via `GET /v1/shipments/{awb}` on lost responses -> updates `Shipment`, `Conversation`, and `TimelineEvent` before returning the HTTP response.

---

## 3. Actual Database Schema

See [ARCHITECTURE.md](ARCHITECTURE.md) §2–3 for the complete Mermaid ER diagram and 13-table specification (`tenants`, `brands`, `shipments`, `ndr_events`, `conversations`, `messages`, `timeline_events`, `action_executions`, `reminder_jobs`, `opt_outs`, `ai_usage`, `evaluation_results`, `poll_cursor`). Key integrity constraints verified in tests and production Postgres:
- `uq_ndr_tenant_id`: `(tenant_id, ndr_id)` on `ndr_events`
- `uq_shipment_tenant_awb`: `(tenant_id, awb)` on `shipments`
- `action_executions.idempotency_key`: unique index preventing duplicate courier writes across concurrent requests or workers
- `uq_reminder_once`: `(conversation_id, kind)` on `reminder_jobs` guaranteeing at most 1 reminder per conversation
- `uq_optout_tenant_awb`: `(tenant_id, awb)` on `opt_outs` storing SHA-256 `phone_hash`

---

## 4. Important Functions & Their Purpose

- `config.normalize_database_url(url)`: converts `postgres://` / `postgresql://` / `postgresql+psycopg2://` to `postgresql+psycopg://` without stripping passwords (`%40`) or SSL parameters.
- `masking.mask_for_ai_with_check(text, ...)`: redacts names, phones, flat/house numbers, street/landmark/city names, pincodes, payments, and IDs; sets `ai_safe=False` so unmasked personal text falls back to local deterministic NLU.
- `nlu.parse(text, context)`: extracts language, intent, priority-weighted dates (`per_page`/corrections/`parso` vs `kal`), slots, addresses, pincodes, yes/no, and generalized STOP phrases.
- `rules.validate_date_and_slot(...)`: enforces IST `today..+3d`, checks Sunday (`weekday() == 6`) before `+3d`, and blocks already-passed same-day slots.
- `actions.idempotency_key_for` & `actions.execute_action`: deterministic SHA-256 claim ledger + read-back `_reconcile` (verifying `line1`, `pincode`, normalized `landmark`, and `city`).
- `routes_ops._ops_tenant(db, role)` & `services.get_or_create_eval_demo_tenant(db)`: isolates `"demo"` sessions cleanly onto `tnt_eval_demo` so evaluators test every feature safely without exposing production credentials, TMS keys, or judge tenants.

---

## 5. Real Bugs Encountered & Actual Fixes

1. **Human takeover bypassed STOP (`orchestrator.py`):** Early order checked `if conv.human_takeover` before checking `nlu.is_opt_out`, silently ignoring `"STOP"` during takeover. Fixed by moving STOP detection ahead of the takeover and terminal state guards.
2. **Negated reschedule parsed as refusal (`nlu.py`):** `"Please do not cancel my order, I want it tomorrow evening"` triggered `rto`/`cancel` keywords. Fixed negation scoping + invoking LLM refinement on conflicting/negated utterances.
3. **Street/city PII leaked (`masking.py`):** `"17 Rosewood Crescent, Srikakulam"` lacked a street-suffix/city rule and bypassed masking. Added `_NUMBERED_STREET_RE`, `_DELIVER_TO_LOC_RE`, `_CITY_AFTER_ADDR_RE`, expanded `_STREET_SUFFIXES`, and conservative `is_safe_for_external_ai` fallback.
4. **`psycopg2` driver mismatch on `postgresql://` URLs (`config.py`, `db.py`, `alembic/env.py`):** Standard Postgres URLs tried loading absent `psycopg2` when only `psycopg` v3 was installed. Added shared `normalize_database_url()` across runtime and Alembic.
5. **Sunday check ordering & lost slot on date correction (`rules.py`, `orchestrator.py`):** Checked `weekday() == 6` before `delta > 3`, and preserved `nlu_res.slot` when an invalid/Sunday date forced a follow-up prompt (`HOLD033` root-cause trace).
6. **Dashboard denominator mismatch (`952` NDRs vs `953` pending) & mobile overflow (`analytics.py`, `ops.html`):** Unified `overview()` to count `distinct(Conversation.shipment_id)` for pipeline states and added `overflow-x: clip` + mobile responsive filter rules (`0` overflow at `390×844`).
7. **Supabase Free Direct host IPv6 incompatibility on Render & `@` URL encoding:** Switched `DATABASE_URL` to Supabase IPv4 Session Pooler (`aws-0-eu-central-1.pooler.supabase.com:5432`, `?sslmode=require`) with `%40`-encoded password, and made `pg_backup_migrate.py` resilient when local `pg_dump` 15 lags remote Postgres 18.
8. **Missing `/favicon.ico` console 404 (`main.py`):** Added `GET /favicon.ico` returning an embedded ICO (`200 OK`, `0` Playwright console errors).

---

## 6. AI Assistance & Verification Scope

See [docs/ai-usage.md](ai-usage.md). Initial boilerplate, NLU regex seeds, test skeletons, and doc drafts used AI assistance and were then verified directly against code and execution:
- `pytest tests/unit tests/integration -q` (**117 passed, 0 skipped**) + `pytest tests/e2e -m live -q` (**5 passed**)
- `eval_harness.py` (**300/300** original, **160/160** hidden dev, **59/60** untuned holdout)
- `verify_judge_http.py` (**5/5** on live Render + Supabase) & `gitleaks` security scan

---

## 7. Incident Role-Play: Wrong Reschedule Explanation

*"A delivery was wrongly rescheduled — explain to Ritu (Ops Head) in 2 minutes."*
1. **Triage in `/ops`:** Search the AWB in Shipment Inbox, open Conversation Detail -> inspect `TimelineEvent` (`CUSTOMER_MESSAGE`, `DETAILS_COLLECTED`, `CONFIRMATION_ASKED`, `TMS_ACTION_REQUESTED` with 8-char idempotency-key prefix, `TMS_ACTION_SUCCEEDED`) and `Actions`.
2. **Root-cause check:** Confirm whether (a) the customer replied YES to a slot they misunderstood, (b) NLU/LLM misparsed a negated/corrected utterance, or (c) a duplicate write occurred (checked by inspecting `action_executions` idempotency key — one unique key per logical payload).
3. **Containment & correction:** Click **Take over** in `/ops`, send a clear clarification via manual message (blocked automatically if opted out), collect the customer's true date/slot, and schedule the new logical payload (different payload hashes to a fresh `Idempotency-Key` and overwrites `next_attempt` on the TMS).
4. **Prevention:** Add the exact phrasing to `tests/integration/test_security_reliability.py` and re-run `pytest` + `eval_harness.py`.

---

## 8. Scoping & Week-One Rollout Metrics

- **Pilot Trade-offs:** 1 reminder at 60m + human escalation at 120m (configurable per brand in `brands`); INR 175 RTO savings midpoint and INR 0.20/message baseline assumptions; deterministic templates default so AI cost stays low (`$0.0001`/call with Groq selective refinement).
- **Week-One Rollout Plan:** Roll out to 2 pilot brands first, tracking: `<30m` contact rate, response rate & accuracy by language/reason, Sunday rejection count, median resolution time, escalation rate, idempotency cache-hit rate, TMS retry/429 rates, unit economics (cost/rescued target `<= INR 10`), and 2-week control-cohort final delivery lift while reviewing 20 conversations/day with Fatima's desk.

---

## 9. Technical Interview Questions & Answers

See [docs/interview-prep.md](interview-prep.md) for concise Q&A covering wrong-reschedule triage, hybrid AI+rules ownership, PII masking HTTP tests, STOP precedence during takeover, idempotent TMS reconciliation, and honest holdout evaluation.
