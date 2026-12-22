# Dellivery NDR Rescue

**India AI Open — Round 2 · Forward Deployed Engineer (Build Track)**

Automated, multilingual Cash-on-Delivery (COD) non-delivery (NDR) rescue agent and operations platform for Dellivery. Contacts customers in **English, Hindi (Devanagari), Hinglish, and Tamil (+ Tanglish)**, resolves failures under strict deterministic business/safety rules, writes outcomes idempotently back to the TMS, and lets operations agents inspect timelines or take over any conversation live.

- **Live Application:** https://dellivery-ndr-rescue-1fk7.onrender.com
- **Customer Chat Demo:** https://dellivery-ndr-rescue-1fk7.onrender.com/chat
- **Operations Console (Evaluator Demo & Admin):** https://dellivery-ndr-rescue-1fk7.onrender.com/ops
- **Architecture & Diagrams:** [ARCHITECTURE.md](ARCHITECTURE.md)
- **Discovery Brief (2-page spec):** [docs/discovery.md](docs/discovery.md)
- **AI Usage Log:** [docs/ai-usage.md](docs/ai-usage.md)
- **Evaluation Report:** [docs/eval-report.md](docs/eval-report.md)
- **Walkthrough & Interview Prep:** [docs/walkthrough.md](docs/walkthrough.md) · [docs/interview-prep.md](docs/interview-prep.md)

---

## Evaluator Demo Access (No Admin Password Required)

Because the competition submission portal has no separate administrator credential field, `/ops` includes a dedicated **isolated evaluator sandbox** accessible in one click:

1. Open **https://dellivery-ndr-rescue-1fk7.onrender.com/ops**.
2. Click **`Explore Demo Dashboard`** (below the admin sign-in form — calls `POST /api/ops/demo-login`).
3. Inside **`Sandbox Demo Mode`**, evaluators can interactively test every required dashboard capability using synthetic data (`AWBDEMO0001`–`AWBDEMO0010` across all 10 brands, 4 languages, and 5 failure reasons):
   - **Overview KPIs** with metric definitions and scheduled-vs-delivered disclosure
   - **Live Shipment Inbox** with AWB search, state/reason/language/brand/date/escalation filters, and pagination
   - **Conversation Detail & Audit Timeline** (messages, masked payloads, `ActionExecution` idempotency keys, `ReminderJob` rows)
   - **Human Takeover -> Manual Messaging -> Release to AI**
   - **Analytics** charts and breakdowns
   - **Brand Configuration Demo** (`tone`, `languages`, `allowed_actions`, reminder/escalation timers) scoped strictly to the synthetic demo tenant (`tnt_eval_demo`)
4. **Strict Isolation Guarantees:** Demo sessions are locked at the API layer (`conv.tenant_id == tenant.id`, `brand.tenant_id == tenant.id`) to synthetic sandbox data only. Demo users **cannot** read or modify production shipments/settings, real customer records, judge tenants, TMS API keys, or administrator credentials.

### Judge API Endpoints (`EVAL_ENABLED=true`)
```bash
# 1. Start evaluation conversation (isolated per supplied TMS key)
curl -X POST https://dellivery-ndr-rescue-1fk7.onrender.com/api/eval/conversations \
  -H 'Content-Type: application/json' \
  -d '{"awb":"<awb-in-your-tenant>","tms_api_key":"<judge-key>"}'
# -> {"conversation_id":"...","messages":[{"text":"..."}]}

# 2. Send customer message (synchronous TMS write-back completes before response)
curl -X POST https://dellivery-ndr-rescue-1fk7.onrender.com/api/eval/conversations/<id>/messages \
  -H 'Content-Type: application/json' \
  -d '{"text":"Please do not cancel my order, I want it tomorrow evening"}'
# -> {"messages":[{"text":"..."}]}
```

---

## Submission Requirement Checklist (M1–M6, G1–G2 & Bonus)

| Requirement | Scope | Status | Implementation Evidence |
| --- | --- | --- | --- |
| **M1 — Discovery & Scoping** | 2-page discovery doc, problem/users/metrics/assumptions/rollout | **Complete** | [docs/discovery.md](docs/discovery.md) (verified 2-page PDF render), [docs/metrics.md](docs/metrics.md) |
| **M2 — TMS Integration** | Webhook + paginated poll dedup, 30/min shared limiter, 429/5xx backoff, idempotent writes & read reconciliation | **Complete** | `app/tms/client.py`, `app/tms/ratelimit.py`, `app/tms/actions.py`, `app/ingest/poller.py` |
| **M3 — Multilingual Agent & Safety** | En/Hi/Hinglish/Ta agent, hybrid LLM+rules, IST + Sunday + slot rules, pincode check, STOP precedence, PII boundary | **Complete** | `app/conversation/{nlu,llm,rules,orchestrator,replies}.py`, `app/safety/masking.py` |
| **M4 — Ops Console & Chat** | 5-page ops console (Overview, Inbox, Conversation Takeover/Manual/Release, Analytics, Brands), isolated demo access, mobile `/chat` | **Complete** | `app/api/routes_{ops,chat}.py`, `app/static/{index,chat,ops}.html` |
| **M5 — Public Deployment & Judge API** | Persistent HTTPS Render + Supabase Postgres 17.12, exact judge contract, isolated tenants, `cron-job.org` keep-alive | **Complete** | `render.yaml`, `Dockerfile`, `app/api/routes_eval.py`, [DEPLOYMENT.md](DEPLOYMENT.md) |
| **M6 — Docs & Submission Hygiene** | Root `ARCHITECTURE.md`, updated `README.md`, walkthrough prep, gitleaks audit, git history & reproducible ZIP/bundle | **Complete** | [ARCHITECTURE.md](ARCHITECTURE.md), [docs/walkthrough.md](docs/walkthrough.md), `.env.example` |
| **G1 — Benchmark & Hidden Evals** | 300 original + 160 hidden-dev + 60 untuned holdout evals + external HTTP judge script | **Complete** | [scripts/eval_harness.py](scripts/eval_harness.py), [docs/eval-report.md](docs/eval-report.md), [scripts/verify_judge_http.py](scripts/verify_judge_http.py) |
| **G2 — Architecture & Walkthrough Prep** | Module-by-module guide, DB schema, bug postmortems, incident role-play & Q&A | **Complete** | [docs/walkthrough.md](docs/walkthrough.md), [docs/interview-prep.md](docs/interview-prep.md) |
| **Bonus — Pincode / Native Hi+Ta / Brands / Unit Economics** | Live `GET /v1/pincodes/{pin}`, native Hindi & Tamil replies, per-brand DB config, real cost-per-rescued SQL math | **Implemented** | `app/conversation/{rules,replies}.py`, `app/ops/analytics.py`, `app/api/routes_ops.py` |
| **Bonus — Outbound Voice Calling** | Automated voice calls via telephony provider | **Not implemented** | Omitted — no authorized sandbox telephony number or paid voice credentials provided |

---

## Verified Test & Evaluation Results

| Suite | Result | Details |
| --- | --- | --- |
| **Unit + Integration Tests (`pytest tests/unit tests/integration -q`)** | **117 passed, 0 skipped** | Rules, NLU, masking HTTP payload interception, STOP precedence, idempotency, Postgres URL normalization, restart persistence, favicon `200`, isolated evaluator demo dashboard |
| **Live TMS E2E (`pytest tests/e2e -m live -q`)** | **5 passed** | Real sandbox judge endpoints, Hindi address+serviceability, Tamil prepaid+STOP, `/chat` demo |
| **Original 300 Conversations (Local / Live)** | **300/300 (100.0%)** / **300/300 (100.0%)** | 0 incorrect business actions, 0 safety violations |
| **Hidden Dev 160 (Local / Local+Groq / Live)** | **160/160 (100.0%)** / **160/160** / **155/160 (96.9%)** | All 5 live rejections verified `serviceable: false` in TMS (`tms_unserviceable_pincode`) |
| **Untuned Holdout 60 (Local / Local+Groq / Live)** | **59/60 (98.3%)** / **59/60** / **57/60 (95.0%)** | `HOLD033` targets Friday where `"परसों"` lands on Sunday; 3 live rejections are `tms_unserviceable_pincode` |
| **Public HTTP Judge Verification (`verify_judge_http.py`)** | **5/5 passed** | Verified externally against `https://dellivery-ndr-rescue-1fk7.onrender.com` backed by Supabase PostgreSQL 17.12 |

---

## Local & Docker Setup

### Local Development
```bash
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

export APP_SECRET=$(python -c "import secrets; print(secrets.token_hex(32))")
export ADMIN_PASSWORD="your-strong-password"
export EVAL_ENABLED=true
# Optional PostgreSQL (defaults to local SQLite):
# export DATABASE_URL="postgresql://user:pass@host:5432/db?sslmode=require"
# Optional Groq hybrid NLU:
# export LLM_PROVIDER=groq LLM_BASE_URL=https://api.groq.com/openai/v1 LLM_MODEL=qwen/qwen3.8-27b LLM_API_KEY=...

alembic upgrade head
uvicorn app.main:app --port 8000
```

### Docker Compose (API + PostgreSQL 16)
```bash
cp .env.example .env
# Edit .env with strong APP_SECRET, ADMIN_PASSWORD, and optional LLM_API_KEY
docker compose up --build -d
```

---

## Environment Variables

| Variable | Default | Description |
| --- | --- | --- |
| `ENVIRONMENT` | `development` | Set to `production` in cloud deploys (enforces strong `APP_SECRET` and non-default `ADMIN_PASSWORD`) |
| `DATABASE_URL` | `sqlite:///./ndr_rescue.db` | Auto-normalized (`postgres://`, `postgresql://`, `postgresql+psycopg2://` -> `postgresql+psycopg://`) with SSL/query params preserved |
| `APP_SECRET` | dev fallback in dev only | Secret used for HMAC-signed `/ops` cookies and Fernet key encryption (required `>= 16` chars in production) |
| `ADMIN_USER` / `ADMIN_PASSWORD` | `admin` / dev fallback | Full admin login for `/ops` (production rejects `"demo-admin"` or weak defaults) |
| `EVAL_ENABLED` | `true` | Enables `POST /api/eval/conversations` and `.../messages` |
| `TMS_BASE_URL` | `https://d2fx6o52qv8n2b.cloudfront.net` | Dellivery TMS sandbox base URL |
| `TMS_API_KEY` | empty (self-provisions) | Optional fixed tenant key; self-provisions a sandbox key if omitted |
| `LLM_PROVIDER` | `none` | `groq` \| `gemini` \| `openai_compat` \| `zai` \| `none` |
| `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` | — | Provider credentials and model (live deployment uses Groq `qwen/qwen3.8-27b`) |
| `POLL_INTERVAL_SEC` | `45` | TMS NDR polling interval |
| `REMINDER_AFTER_MIN` / `ESCALATE_AFTER_MIN` | `60` / `120` | Default reminder & human-escalation timings |
| `RTO_COST_INR` / `MSG_COST_INR` | `175` / `0.20` | Unit-economics parameters |

---

## Hosting Configuration & Known Limitations

- **Live Hosting Architecture:** Render Free Docker Web Service (`https://dellivery-ndr-rescue-1fk7.onrender.com`, `/healthz`) connected via `?sslmode=require` to **Supabase PostgreSQL 17.12 IPv4 Session Pooler** (`aws-0-eu-central-1.pooler.supabase.com:5432`, avoiding Render's 30-day free Postgres expiration and Supabase's IPv6-only direct hostname). Kept warm past Render's 15-min idle window and Supabase's 7-day pause window via external `cron-job.org` `GET /healthz` pings (`*/12 * * * *`, staying within Render's 750 free monthly workspace hours when single-service).
- **Backup & Migration Tooling:** [scripts/pg_backup_migrate.py](scripts/pg_backup_migrate.py) provides portable JSON snapshots + optional `pg_dump`, Alembic migration, 13-table parity checks, and `--restore-only --replace` rollback.
- **Known Limitations:**
  - TMS sandbox confirms scheduled actions only (`Scheduled != delivered`); final delivery lift is measured during live rollout.
  - Public TMS rejects pincodes outside its seeded serviceable list (`tms_unserviceable_pincode`).
  - `HOLD033` runs on simulated Friday where Hindi `"परसों"` hits Sunday and is blocked by deterministic rules.
  - Outbound voice calling bonus is unimplemented.
