# Architecture — Dellivery NDR Rescue

## 1. System Architecture Diagram

```mermaid
flowchart LR
    TMS["Dellivery TMS Sandbox<br/>(30 req/min/key, 500s, dropped webhooks)"]
    CUST["Customer Web Chat<br/>(/chat)"]
    OPS["Operations Console<br/>(/ops: Admin &amp; Isolated Demo)"]
    JUDGE["Judge Harness<br/>(POST /api/eval/conversations)"]

    TMS -->|"Webhook POST /api/webhooks/tms"| INGEST["Ingest &amp; Dedup<br/>(app/ingest/poller.py)"]
    SCHED["Scheduler Loops<br/>(_poll_loop 45s, _jobs_loop 20s)"] -->|"Paginated Poll GET /v1/ndr"| INGEST

    INGEST --> ORCH["Conversation Orchestrator<br/>(app/conversation/orchestrator.py)"]
    CUST -->|"/api/chat/{token}/messages"| ORCH
    JUDGE -->|"Synchronous Turn Execution"| ORCH
    OPS -->|"/api/ops/* (HMAC Cookie Auth)"| API_OPS["Ops API<br/>(app/api/routes_ops.py)"]
    API_OPS -->|"Takeover / Release / Manual"| ORCH
    API_OPS -->|"SQL Analytics"| ANALYTICS["Analytics Engine<br/>(app/ops/analytics.py)"]

    ORCH --> NLU["Deterministic Multilingual NLU<br/>(en / hi / hinglish / ta)"]
    ORCH -->|"Masked Text Only (when ambiguous/negated)"| MASK["Privacy Boundary<br/>(app/safety/masking.py)"]
    MASK -->|"Safe Redacted Text"| LLM["Pluggable LLM (Groq / Gemini)<br/>(app/conversation/llm.py)"]
    LLM -->|"Pydantic LlmSuggestion"| ORCH
    ORCH --> RULES["Deterministic Business Rules<br/>(app/conversation/rules.py)"]
    RULES --> ACT["Idempotent Action Executor<br/>(app/tms/actions.py)"]

    ACT -->|"Stable Idempotency-Key + Retry/Backoff"| CLIENT["TMS Client &amp; Shared flock Limiter<br/>(app/tms/client.py, ratelimit.py)"]
    CLIENT --> TMS

    ORCH --> DB[("PostgreSQL 17.12 (Supabase Pooler)<br/>/ SQLite Dev Fallback")]
    ACT --> DB
    INGEST --> DB
    SCHED --> DB
    ANALYTICS --> DB
```

---

## 2. Module Index

| Module | Responsibility |
| --- | --- |
| `backend/app/main.py` | FastAPI factory, health/readiness/favicon endpoints, static SPA serving, startup schema guard |
| `backend/app/config.py` | `Settings` + shared `normalize_database_url()` (`postgresql+psycopg://`), production secret enforcement |
| `backend/app/db.py` | SQLAlchemy engine lifecycle, SQLite WAL pragmas, PostgreSQL `pool_pre_ping`, sessions & `ping()` |
| `backend/app/models.py` | 13 relational tables and uniqueness/index constraints across tenants, actions, jobs, and telemetry |
| `backend/app/services.py` | Fernet TMS key encryption, thread-safe client cache, pilot/judge/isolated-demo tenant provisioning |
| `backend/app/ingest/poller.py` | Webhook handler + paginated TMS poller with `(tenant_id, ndr_id)` idempotent deduplication |
| `backend/app/tms/client.py` | Per-thread `httpx.Client` TMS wrapper with hashed `kid` logs, 429 `Retry-After`, backoff+jitter retries |
| `backend/app/tms/ratelimit.py` | Shared `30 req/min/key` sliding-window limiter using `fcntl.flock` across workers |
| `backend/app/tms/actions.py` | SHA-256 `Idempotency-Key` claim ledger, read-back `_reconcile()`, and crash/restart recovery |
| `backend/app/conversation/states.py` | 11 conversation states and `can_transition()` transition guard (`OPTED_OUT` always permitted) |
| `backend/app/conversation/nlu.py` | Multilingual NLU (`en`, `hi`, `hinglish`, `ta` + Tanglish), negation handling, generalized STOP detection |
| `backend/app/conversation/llm.py` | Pluggable Groq / Gemini / OpenAI-compatible refinement returning Pydantic-validated `LlmSuggestion` |
| `backend/app/conversation/rules.py` | IST `today..+3d` date resolution, Sunday ban, passed-slot cutoffs, 6-digit + live serviceability check |
| `backend/app/conversation/replies.py` | Deterministic multilingual templates (zero unauthorized promises; TMS-issued payment links only) |
| `backend/app/conversation/orchestrator.py` | State machine, pre-takeover STOP precedence, PII-gated LLM fallback, reminders, takeover & release |
| `backend/app/safety/masking.py` | PII boundary (`mask_for_ai_with_check`), typed placeholders, log/secret redaction, SHA-256 `hash_phone` |
| `backend/app/ops/analytics.py` | Real SQL KPIs & trend analytics with `distinct(shipment_id)` denominators |
| `backend/app/api/routes_*.py` | Customer chat (`/api/chat`), Operations console (`/api/ops`), Judge APIs (`/api/eval`), Webhook |
| `backend/app/scheduler.py` | Asyncio polling (`45s`) & due reminder / action reconciliation loops (`20s`) |

---

## 3. Database ER Diagram

```mermaid
erDiagram
    TENANTS ||--o{ BRANDS : "configures"
    TENANTS ||--o{ SHIPMENTS : "owns"
    TENANTS ||--o{ NDR_EVENTS : "ingests"
    TENANTS ||--o{ CONVERSATIONS : "scopes"
    TENANTS ||--o{ OPT_OUTS : "enforces"
    TENANTS ||--o{ ACTION_EXECUTIONS : "tracks"
    TENANTS ||--o{ REMINDER_JOBS : "schedules"
    TENANTS ||--o| POLL_CURSOR : "tracks"

    SHIPMENTS ||--o{ CONVERSATIONS : "has"
    SHIPMENTS ||--o{ TIMELINE_EVENTS : "logs"
    SHIPMENTS ||--o{ ACTION_EXECUTIONS : "executes"

    CONVERSATIONS ||--o{ MESSAGES : "contains"
    CONVERSATIONS ||--o{ TIMELINE_EVENTS : "records"
    CONVERSATIONS ||--o{ ACTION_EXECUTIONS : "triggers"
    CONVERSATIONS ||--o{ REMINDER_JOBS : "arms"

    TENANTS {
        string id PK
        string name
        text tms_api_key_enc
        string tms_key_hash
        boolean is_judge
    }
    BRANDS {
        int id PK
        string tenant_id FK
        string name
        string tone
        string languages
        string allowed_actions
        int reminder_after_min
        int escalate_after_min
    }
    SHIPMENTS {
        string id PK
        string tenant_id FK
        string awb
        string brand
        string status
        string payment_mode
        float cod_amount
        string addr_line1
        string addr_landmark
        string addr_city
        string addr_pincode
        boolean opted_out
    }
    NDR_EVENTS {
        int id PK
        string tenant_id FK
        string ndr_id
        string awb
        string reason_code
    }
    CONVERSATIONS {
        string id PK
        string tenant_id FK
        string shipment_id FK
        string awb
        string state
        string outcome
        string language
        boolean human_takeover
        boolean opted_out
        string chat_token
    }
    MESSAGES {
        int id PK
        string conversation_id FK
        int seq
        string role
        text text
    }
    TIMELINE_EVENTS {
        int id PK
        string tenant_id FK
        string shipment_id FK
        string conversation_id FK
        string event
        text detail
    }
    ACTION_EXECUTIONS {
        string id PK
        string tenant_id FK
        string conversation_id FK
        string awb
        string action_type
        string idempotency_key
        string status
        int attempts
    }
    REMINDER_JOBS {
        int id PK
        string conversation_id FK
        string tenant_id FK
        string kind
        datetime run_at
        string status
    }
    OPT_OUTS {
        int id PK
        string tenant_id FK
        string awb
        string phone_hash
    }
    AI_USAGE {
        int id PK
        string conversation_id
        string provider
        string model
        int prompt_tokens
        int completion_tokens
        float cost_usd
        int latency_ms
    }
    EVALUATION_RESULTS {
        int id PK
        string sample_id
        string mode
        string expected_action
        string actual_outcome
        boolean passed
    }
    POLL_CURSOR {
        string id PK
        datetime last_polled_at
        boolean webhook_registered
    }
```

---

## 4. Database Tables & Relationships

Defined in `backend/app/models.py` and migrated via Alembic (`0001_initial.py`, `0002_add_ai_latency_and_landmark.py`):

| Table | Purpose & Constraints | Key Relationships |
| --- | --- | --- |
| `tenants` | Tenant isolation (`default` pilot tenant, per-key `judge` tenants, and `tnt_eval_demo` sandbox). Stores Fernet-encrypted TMS API key and SHA-256 `tms_key_hash`. | Parent of all tenant-scoped tables. |
| `brands` | Per-brand tone, enabled languages, allowed actions, reminder/escalation timers. Unique `(tenant_id, name)`. | Scoped to `tenants.id`. |
| `shipments` | Local synchronized mirror of failed COD orders (`status`, `payment_mode`, address + `addr_landmark`, `next_attempt_date/slot`, `opted_out`). Unique `(tenant_id, awb)`. | References `tenants.id`. |
| `ndr_events` | Raw ingested webhook/poller events. Unique `(tenant_id, ndr_id)` guarantees idempotent dedup across overlapping polls and webhooks. | References `tenants.id`. |
| `conversations` | Persistent conversation state, `collected` JSON, `pending_action` JSON, `outcome`, `human_takeover`, `opted_out`, unguessable `chat_token`. | References `tenants.id`, `shipments.id`. |
| `messages` | Ordered chat transcript (`agent`, `customer`, `human_agent`, `system`) via `seq`. | References `conversations.id` (`cascade="all, delete-orphan"`). |
| `timeline_events` | Masked per-shipment audit trail (`NDR_RECEIVED`, `OUTREACH_SENT`, `TMS_ACTION_SUCCEEDED`, `HUMAN_TAKEOVER`, `STOP_OPT_OUT`, etc.). | `conversation_id` nullable for shipment-level events before conversation open. |
| `action_executions` | Idempotency ledger. Unique `idempotency_key` claims each logical TMS write (`pending` -> `succeeded` / `uncertain` / `failed`). | References `tenants.id`, `conversations.id`, `shipments.id`. |
| `reminder_jobs` | DB-backed timers (`kind` in `reminder`, `escalate`). Unique `(conversation_id, kind)` prevents duplicate reminders across restarts. | References `conversations.id`, `tenants.id`. |
| `opt_outs` | Tenant-scoped permanent opt-out registry storing `hash_phone(phone)` (never raw phone) + unique `(tenant_id, awb)`. | Checked before every inbound/outbound send and new NDR open. |
| `ai_usage` | Masked token, USD cost, and `latency_ms` accounting per LLM call. | Indexed by `conversation_id`. |
| `evaluation_results` | Stored harness outcomes (`sample_id`, `mode`, `passed`, `latency_ms`). | Used by evaluation reporting. |
| `poll_cursor` | Tracks `last_polled_at` and `webhook_registered` per tenant. | 1:1 with `tenants.id`. |

---

## 5. Conversation State Machine

Defined in `backend/app/conversation/states.py` and enforced by `can_transition(src, dst)` inside per-conversation thread locks (`conv_lock`):

```mermaid
stateDiagram-v2
    [*] --> NEW
    NEW --> AWAITING_CUSTOMER : Outreach sent + reminder armed
    AWAITING_CUSTOMER --> COLLECTING_DETAILS : Partial or invalid details
    AWAITING_CUSTOMER --> AWAITING_CONFIRMATION : Valid slot/address/payment parsed
    AWAITING_CUSTOMER --> HUMAN_TAKEOVER : Ops Take Over
    AWAITING_CUSTOMER --> ESCALATED : Escalation job due (no reply)
    AWAITING_CUSTOMER --> CLOSED : Abusive close / unsupported

    COLLECTING_DETAILS --> COLLECTING_DETAILS : Invalid date/Sunday/unserviceable PIN
    COLLECTING_DETAILS --> AWAITING_CONFIRMATION : Valid details assembled
    COLLECTING_DETAILS --> ACTION_PENDING : Single-turn confirm + details
    COLLECTING_DETAILS --> HUMAN_TAKEOVER : Ops Take Over

    AWAITING_CONFIRMATION --> COLLECTING_DETAILS : Customer corrects slot/date/address
    AWAITING_CONFIRMATION --> ACTION_PENDING : Explicit YES confirmed
    ACTION_PENDING --> RESOLVED : Reattempt / Address / Prepaid succeeded
    ACTION_PENDING --> REFUSED : RTO confirmed
    ACTION_PENDING --> COLLECTING_DETAILS : TMS 422 / unconfirmed failure

    AWAITING_CUSTOMER --> OPTED_OUT : STOP / opt-out (pre-takeover guard)
    COLLECTING_DETAILS --> OPTED_OUT : STOP / opt-out
    AWAITING_CONFIRMATION --> OPTED_OUT : STOP / opt-out
    HUMAN_TAKEOVER --> OPTED_OUT : STOP honored even during takeover
    ESCALATED --> OPTED_OUT : STOP honored even when escalated
    RESOLVED --> OPTED_OUT : STOP honored post-resolution
    HUMAN_TAKEOVER --> AWAITING_CUSTOMER : Ops Release to AI
```

---

## 6. Complete Request Lifecycle

### A. Judge Evaluation Flow (Synchronous)
1. **Start (`POST /api/eval/conversations`):**
   - Validates `EVAL_ENABLED=true` and applies per-IP sliding-window protection (`_rate_check`, `120/min`, `burst=40`).
   - Reads the live NDR from the TMS (`client.find_ndr_by_awb(awb)`) using the caller's `tms_api_key` (`401` on bad key, `404` if missing, raw key never logged).
   - Creates/fetches an isolated tenant via `get_or_create_judge_tenant(db, key)` (`sha256("k:" + key)`).
   - Runs `process_ndr_payload(db, tenant, ev)` -> creates `Shipment`, `Conversation`, opening message in customer's preferred language, and `ReminderJob`. Returns `{"conversation_id": ..., "messages": [{"text": ...}]}`.
2. **Customer Turn (`POST /api/eval/conversations/{id}/messages`):**
   - `handle_customer_message` acquires `conv_lock(conv_id)`.
   - **Pre-guard STOP check** runs *before* `HUMAN_TAKEOVER` or terminal state checks.
   - Deterministic `nlu.parse()` runs across English, Hindi, Hinglish, and Tamil (+ Tanglish).
   - If `_should_invoke_llm()` triggers (unknown intent, negation + date, multiple dates, low confidence, short confirmation outside `AWAITING_CONFIRMATION`), `mask_for_ai_with_check()` strips PII and gates external LLM calls (`is_safe_for_external_ai`).
   - `rules.py` validates IST window (`today..+3d`, never Sunday, passed-slot cutoffs `<12:00`, `<17:00`, `<21:00`), 6-digit pincode syntax, and live TMS `check_pincode` serviceability.
   - On confirmation, `actions.execute_action()` completes the synchronous TMS write (or reconciles before responding) so TMS state is already updated when HTTP `200` returns `{"messages": [...]}`.

### B. Background Ingestion & Webhooks
- `POST /api/webhooks/tms` receives webhook NDRs (`process_ndr_payload`) while `_poll_loop` walks every page of `GET /v1/ndr?status=open` every `45s` (`POLL_INTERVAL_SEC`) to recover dropped webhooks cleanly via unique `(tenant_id, ndr_id)`.

---

## 7. AI vs. Deterministic Rules

| Concern | Owner | Module |
| --- | --- | --- |
| Language, intent, date/slot/address/PIN extraction | Deterministic NLU first; selective LLM refinement when ambiguous/negated/multi-intent | `nlu.py`, `llm.py` |
| Structured schema enforcement | Pydantic `LlmSuggestion` validation; unknown/disallowed fields discarded | `llm.py` |
| Date range (`today..+3d` IST), Sunday ban, passed-slot cutoff | 100% Deterministic Rules (LLM never decides dates/validity) | `rules.py` |
| 6-digit pincode format & live serviceability (`GET /v1/pincodes/{pin}`) | 100% Deterministic Rules (`300s` TTL cache) | `rules.py`, `client.py` |
| STOP / opt-out, abuse handling, no-discount/no-refund guarantee | 100% Deterministic Guard (`_do_opt_out`, `_do_abusive_close`) | `orchestrator.py`, `nlu.py` |
| Explicit consent & TMS writes | State machine + Idempotent Action Executor (LLM has zero tools/SQL/HTTP) | `orchestrator.py`, `actions.py` |
| Customer reply copy | Deterministic multilingual templates (`en`, `hi`, `hinglish`, `ta`) | `replies.py` |

---

## 8. TMS Integration Architecture

Implemented in `backend/app/tms/client.py`:
- **Per-key thread-safe clients (`TmsClient`):** `services.client_for_key(api_key)` caches one `TmsClient` per key, maintaining a per-thread `httpx.Client` (`timeout=20.0s`, `max_retries=5`) and logging only 12-char hashed `key_id(api_key)` prefixes (`kid`).
- **Supported Sandbox Endpoints:**
  - `GET /v1/ndr?status=open&page=N&per_page=50` / `?awb=...`
  - `GET /v1/shipments/{awb}`
  - `GET /v1/pincodes/{pin}`
  - `POST /v1/shipments/{awb}/reattempt`
  - `POST /v1/shipments/{awb}/address`
  - `POST /v1/shipments/{awb}/payment-link`
  - `POST /v1/shipments/{awb}/rto`
  - `POST /v1/shipments/{awb}/opt-out`
  - `POST /v1/webhooks` (`register_webhook`)

---

## 9. Idempotency & Lost-Response Recovery

Implemented in `backend/app/tms/actions.py`:
1. **Deterministic Idempotency Key:** `idempotency_key_for(tenant_id, awb, action_type, payload)` computes `sha256(f"{tenant_id}|{awb}|{action_type}|{canonical_json_payload}")` — never a random UUID.
2. **Database Claim Guard:** Inserts `ActionExecution(status="pending")` with a unique index on `idempotency_key`. Competing workers hit `IntegrityError` and inspect the existing row instead of firing a second write.
3. **Cache & Crash Recovery:** If `status == "succeeded"`, cached response returns immediately without calling the TMS. If `status in ("pending", "uncertain")` and `attempts > 0`, `_reconcile()` reads `GET /v1/shipments/{awb}` *before* retrying `POST`.
4. **Strict Reconciliation (`_reconcile`):**
   - `reattempt`: verifies `status == REATTEMPT_SCHEDULED` and `next_attempt.{date, slot}` match payload.
   - `address`: verifies `line1`, `pincode`, normalized `landmark`, and `city` (when sent) match TMS state, plus timeline confirmation.
   - `prepaid`: checks `payment_mode == PREPAID_PENDING` or issued `payment_link`.
   - `rto` / `opt_out`: verifies `status == RTO_CONFIRMED` / `opted_out is True`.
   - Only transitions to `"succeeded"` on `2xx` or confirmed read-back; ambiguous transport failures stay `"uncertain"` and retry cleanly in `_jobs_once()` via `reconcile_pending_actions()`.

---

## 10. Rate Limiting & Retry Logic

- **Shared Cross-Worker Limiter (`app/tms/ratelimit.py`):** `RateLimiterRegistry(max_per_minute=30)` enforces the 30 req/min/key TMS ceiling across **both threads and multiple worker processes** via an `fcntl.flock(LOCK_EX)`-guarded sliding-window JSON state file (with in-process `threading.Lock` fallback on non-POSIX systems).
- **Retry Strategy (`app/tms/client.py`):**
  - `401` -> immediate `TmsAuthError` (non-retryable)
  - `404` / `422` -> immediate non-retryable `TmsError` / `TmsValidationError`
  - `429` -> honors `Retry-After` header (capped at `60.0s`) and retries with the **same** `Idempotency-Key`
  - `5xx` / timeout / transport error -> retries up to `max_retries=5` using capped exponential backoff with full jitter: `random.uniform(0, min(0.5 * (2 ** (attempt - 1)), 8.0))`

---

## 11. Privacy Protection (`app/safety/masking.py`)

- **Strict Pre-AI Privacy Boundary (`mask_for_ai_with_check`):** Before any external LLM request (`OpenAiCompatProvider` / `ZaiCliProvider`):
  1. `mask_text_for_ai()` replaces known customer tokens, name introductions (`my name is ...`), phone numbers, emails, payment/UPI/card hints, flat/house numbers (`[FLAT]`), street/locality phrases (`_NUMBERED_STREET_RE`, `_STREET_SUFFIXES`, `_DELIVER_TO_LOC_RE` -> `[ADDRESS]`), landmarks (`[LANDMARK]`), cities (`_CITY_AFTER_ADDR_RE` -> `[CITY]`), 6-digit pincodes (`[PINCODE]`), URLs, and AWB/order IDs (`[ID]`).
  2. `is_safe_for_external_ai()` conservatively checks for unmasked numbered phrases, location prepositions + capitalized names, multi-word proper-noun spans, or address keywords + digits; if unmasked sensitivity is possible, `mask_for_ai_with_check()` marks `ai_safe=False` so `orchestrator.py` skips the external LLM (`AI_PRIVACY_FALLBACK`) and handles the turn deterministically offline.
- **Zero-PII System Prompts & Logs:** System prompts omit customer name/phone/address; `mask_text_for_log()` and `redact_secrets()` strip phones, long digit runs, bearer/API keys (`gsk_`, `sk-`, `AIza`), and redact `http.client`/exception telemetry.
- **Ops & Storage Privacy:** Judge keys are encrypted with Fernet (`SHA-256(APP_SECRET)`); opt-outs store `sha256("p:" + normalized_phone)` (`hash_phone`); Ops APIs mask customer names (`mask_name`) and phones (`mask_phone`).

---

## 12. Human Takeover & Opt-Out Precedence

- **STOP Guard Order (`orchestrator.py`):** In `_handle_locked()`, deterministic STOP / semantic opt-out detection (`_STOP_SEMANTIC_RE` across `en`/`hi`/`hinglish`/`ta` with false-positive guards like `"bus stop"` and `"don't stop sending my order"`) executes **before** checking `conv.opted_out` or `conv.state == HUMAN_TAKEOVER` or terminal states (`RESOLVED`, `ESCALATED`).
- **Opt-Out Persistence Before External Sync (`_do_opt_out`):** Immediately sets `conv.opted_out=True`, `shipment.opted_out=True`, `conv.state=OPTED_OUT`, clears `human_takeover`, upserts `models.OptOut`, cancels all pending `ReminderJob`s, commits locally, and then invokes `POST /v1/shipments/{awb}/opt-out` (even if the TMS call fails, local opt-out suppression holds across AI replies, reminders, manual ops sends, and newly arrived NDRs for that customer within the tenant).
- **Takeover / Release (`routes_ops.py` & `orchestrator.py`):** `human_takeover` switches state to `HUMAN_TAKEOVER` and cancels reminder jobs; `send_manual_message` blocks sending to opted-out conversations; `release_to_agent` restores `AWAITING_CUSTOMER` and re-arms a fresh reminder timer. Both admin sessions and isolated evaluator demo sessions enforce strict `conv.tenant_id == tenant.id` isolation.

---

## 13. Background Scheduler (`backend/app/scheduler.py`)

Runs inside the FastAPI process via `@app.on_event("startup")` (`start_background_tasks`):
- **`_startup_init` / `_bootstrap_once`:** Bootstraps the default pilot tenant (self-provisioning a TMS sandbox tenant when `TMS_API_KEY` is unset), seeds 10 brand configs, and registers `/api/webhooks/tms` when `PUBLIC_BASE_URL` is configured.
- **`_poll_loop`:** Polls open NDR pages every `max(POLL_INTERVAL_SEC, 20)` seconds.
- **`_jobs_loop`:** Wakes every `20s` to execute due `ReminderJob`s (`orchestrator.process_due_jobs`, promoting due `reminder` -> 1 message + schedules `escalate`) and reconciles any interrupted `uncertain`/`pending` actions (`reconcile_pending_actions`).

---

## 14. PostgreSQL & Supabase Deployment Architecture

- **Driver Normalization (`config.py`, `db.py`, `alembic/env.py`):** `normalize_database_url()` rewrites `postgres://`, `postgresql://`, and `postgresql+psycopg2://` to `postgresql+psycopg://` while preserving credentials, `%40`-encoded special characters, SSL, and query parameters (`?sslmode=require`).
- **Live Cloud Topology:**
  - **Web Service:** Render Docker Web Service (`https://dellivery-ndr-rescue-1fk7.onrender.com`, `/healthz`, `ENVIRONMENT=production`, `EVAL_ENABLED=true`, Groq `qwen/qwen3.8-27b`).
  - **Database:** **Supabase PostgreSQL 17.12** accessed via **IPv4 Session Pooler (`aws-0-eu-central-1.pooler.supabase.com:5432`, `?sslmode=require`)** rather than Supabase’s IPv6-only direct host (`db.<ref>.supabase.co`), ensuring full compatibility with Render’s IPv4 egress and SQLAlchemy/Alembic prepared statements.
  - **Uptime & Inactivity Protection:** External `cron-job.org` `GET /healthz` ping every 12 minutes (`*/12 * * * *`) keeps Render awake (preventing 15-min spin-down within the 750 free workspace hrs/mo) and keeps Supabase active (preventing 7-day inactivity pause without Neon’s 100 CU-hr/mo cap).
  - **Migrations & Backups:** `scripts/pg_backup_migrate.py` provides `snapshot.json` + optional `pg_dump` backups, `alembic upgrade head`, 13-table parity verification, and `--restore-only --replace` rollback.

---

## 15. Architecture Trade-Offs

| Decision | Chosen Approach | Trade-Off vs. Alternative |
| --- | --- | --- |
| **Core engine** | Deterministic rules/guards + Pydantic-validated LLM | Slightly less free-form chitchat than an unconstrained agent, but deterministic compliance on IST dates, Sunday blocks, pincodes, STOP, and zero unauthorized discounts. |
| **Runtime packaging** | Single FastAPI process + vanilla HTML/JS SPA + in-process asyncio scheduler | Eliminates Node build pipelines and external worker queues (Redis/Celery); scales cleanly vertically and preserves state in Postgres, while horizontal multi-instance scaling relies on `fcntl.flock` on shared-host setups or distributed locking later. |
| **Scheduler** | DB-backed `reminder_jobs` polled in-process | Survives restarts without losing pending reminders or duplicating them (`UniqueConstraint`), at the cost of a small polling interval (`20s`) rather than sub-second cron precision. |
| **Supabase Pooler Mode** | Session Pooler (`:5432`) over Transaction Pooler (`:6543`) | Keeps full SQLAlchemy/Alembic prepared statement support at a slightly lower connection concurrency ceiling than transaction mode (well suited to pilot traffic). |

---

## 16. Known Limitations

1. **Sandbox final delivery observability:** The TMS sandbox confirms scheduled outcomes (`REATTEMPT_SCHEDULED`, `ADDRESS_UPDATED`, `PREPAID_PENDING`, `RTO_CONFIRMED`, `OPTED_OUT`) but does not emit final door-step delivery completion events; Ops dashboards explicitly note `"Scheduled != delivered"`.
2. **Sandbox pincode whitelist:** Public TMS `GET /v1/pincodes/{pin}` rejects valid Indian pincodes outside the sandbox’s seeded serviceable set (`5/160` hidden-dev and `3/60` holdout live-mode address cases), verified and classified separately as `tms_unserviceable_pincode`.
3. **Simulated Friday Sunday-rule collision (`HOLD033`):** `HOLD033` runs with simulated weekday Friday (`4`), where Hindi `"परसों"` (`+2` days) resolves to Sunday and is rejected per the mandatory Sunday delivery ban (`59/60` untuned holdout).
4. **Render Free single-service cap:** Keeping `https://dellivery-ndr-rescue-1fk7.onrender.com` awake 24/7 via `cron-job.org` uses ~744/750 free monthly workspace hours, requiring no competing always-on Free Web Services in the same Render workspace.
5. **Outbound voice bonus:** Outbound telephony calling is not implemented (no authorized sandbox phone number or telephony credentials configured).
