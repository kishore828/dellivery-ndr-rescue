# Dellivery NDR Rescue

**India AI Open — Round 2 · Forward Deployed Engineer (Build track)**

Automated NDR (non-delivery report) rescue for Dellivery: when a cash-on-delivery shipment
fails on the first attempt, an AI agent contacts the customer on chat within minutes — in the
customer's language (English, Hindi, Hinglish, Tamil) — resolves the failure, and writes the
outcome back to the TMS so the courier sees it on the next run. The operations desk watches
every conversation on a live console and can take over any chat.

> **Status:** working application (M1–M6 + G1 complete). See `docs/walkthrough.md` for the
> full story, `docs/discovery.md` for the discovery document, and `docs/ai-usage.md` for
> what AI assisted with.

---

## The problem

About 18% of Dellivery's COD shipments fail the first attempt (NDR). A 40-person desk in
Gurugram calls customers from a spreadsheet, reaches ~35% of them — often after the courier
has already marked the shipment for return. Each RTO costs the brand INR 150–200 in two-way
freight, and RTO rate is 31%. The pilot targets: contact every NDR customer within 30
minutes, cut RTO below 24%, get re-attempt success above 70%, resolve with a median under
2 hours, and keep cost per rescued shipment near INR 10.

## Features

- **Ingestion** — polls the TMS NDR feed (all pages), deduplicates events, plus an optional
  webhook receiver. Survives restarts; missed events are caught by polling.
- **Reliable TMS integration** — bearer auth, pagination, shared per-key rate limiter
  (30 req/min), retry with exponential backoff + jitter on 5xx/timeouts, `Retry-After`
  handling, and **idempotent writes**: every logical action has a stable Idempotency-Key,
  persisted in the DB, reused across retries, with reconciliation via shipment reads when a
  write's response is lost — preventing duplicate courier bookings in tested failure modes.
- **Multilingual conversation agent** — English, Hindi (Devanagari), Hinglish (Roman), Tamil.
  Deterministic NLU + business rules handle the full NDR domain; a pluggable LLM provider
  (z-ai / Gemini / Groq / any OpenAI-compatible endpoint) refines understanding when
  configured. Structured outputs are validated with Pydantic before anything executes.
- **All TMS business actions** — re-attempt scheduling (today→+3d IST, no Sundays,
  morning/afternoon/evening), address correction with real pincode serviceability checks,
  COD→prepaid switch using the TMS-issued payment link, refusal/RTO confirmation, opt-out.
- **Safety** — STOP opt-out honored immediately and permanently; no refunds/discounts ever
  promised; no OTPs/bank details requested; PII (phones, names, full addresses) masked
  before any third-party AI call and in logs; admin console authenticated.
- **Operations console** — Overview metrics, shipment inbox with filters + search,
  conversation detail with full timeline + human takeover, analytics, brand configuration.
  All metrics are real database queries.
- **Customer chat** — mobile-first, WhatsApp-inspired web chat (original design), typing
  indicator, timestamps, live backend + real TMS actions.
- **Judge endpoints** — `POST /api/eval/conversations` and
  `POST /api/eval/conversations/{id}/messages`, exactly per the evaluation contract.
- **Evaluation harness** — replays all 300 sample conversations against the gold labels,
  measures outcome accuracy by language/reason, action-parameter accuracy, safety
  compliance, latency and cost; writes a real report.

## Architecture

```
TMS webhook/poll ──► Ingestion (dedup on ndr_id) ──► Conversation orchestrator
                                                          │  (state machine)
                       Customer chat (mobile web) ────────┤
                                                          ▼
                        NLU (deterministic + optional LLM) ──► Business rules ──►
                        Action executor (idempotency-key + reconciliation) ──► TMS
                                                          │
                        Scheduler (reminders, escalation) ─┤
                        Ops console (5 pages, takeover) ───┘
```

A deterministic backend controls every business rule and every TMS write. The LLM only
suggests structured intent/entities and reply text; its output is validated and treated as
untrusted. See `docs/architecture.md`.

## Technology stack

- **Backend:** Python 3.12, FastAPI, SQLAlchemy 2, Alembic, Pydantic v2, HTTPX
- **Database:** SQLite (WAL) by default — PostgreSQL via `DATABASE_URL` (docker-compose
  ships Postgres). Chosen for the sandbox deployment target; the schema is portable.
- **Frontend:** hand-rolled responsive SPA (vanilla JS, no build step) served by the API —
  deliberately simpler and more reliable than a Node build chain for a one-service sandbox
  deployment (documented in `docs/walkthrough.md`).
- **AI:** provider abstraction — `zai` (z-ai CLI), any OpenAI-compatible endpoint
  (`LLM_BASE_URL`/`LLM_API_KEY`: Gemini, Groq, OpenAI, …), or none (pure deterministic).
- **Background:** in-process asyncio scheduler with DB-backed job rows (restart-safe).
- **Tests:** pytest (unit + integration with mocked TMS), live e2e against the sandbox,
  300-conversation evaluation harness. GitHub Actions CI.

## Repository layout

```
backend/app/          FastAPI app: models, TMS client, NLU, orchestrator, API routes
backend/tests/        unit / integration / e2e pytest suites
backend/app/static/   customer chat + ops console SPA (served by the API)
docs/                 discovery, architecture, walkthrough, ai-usage, metrics, handoff
scripts/              evaluation harness + report generation
```

## Quick start (local, no Docker)

```bash
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp ../.env.example ../.env          # fill in what you need; TMS key is optional

# create the schema and seed brands
alembic upgrade head

# run the API (serves the chat + ops console too)
uvicorn app.main:app --reload --port 8000
```

Open:

- Customer chat demo: `http://localhost:8000/chat`
- Operations console: `http://localhost:8000/ops` (sign in with `admin` and your configured `ADMIN_PASSWORD`)
- API docs: `http://localhost:8000/docs`

On first boot the app creates its own TMS sandbox tenant automatically
(`POST /v1/sandbox/tenants`) and starts polling. To use an existing key set `TMS_API_KEY`.

## Docker (Postgres + API)

```bash
docker compose up --build
```

## Environment variables

See [.env.example](.env.example) — placeholders only, never commit real keys.

| Variable | Default | Purpose |
| --- | --- | --- |
| `DATABASE_URL` | `sqlite:///./ndr_rescue.db` | SQLite file or Postgres URL (`postgres://` / `postgresql://` auto-normalized to `postgresql+psycopg://`) |
| `TMS_BASE_URL` | `https://d2fx6o52qv8n2b.cloudfront.net` | TMS sandbox base |
| `TMS_API_KEY` | *(empty — auto-provisions a tenant)* | Existing TMS key to use |
| `APP_SECRET` | random per boot (required in prod) | Encrypts stored judge keys, signs sessions |
| `ADMIN_PASSWORD` | random per boot (required in prod) | Ops console login |
| `EVAL_ENABLED` | `false` | Enables the judge evaluation endpoints |
| `LLM_PROVIDER` | `none` | `groq` \| `gemini` \| `openai_compat` \| `zai` \| `none` |
| `LLM_BASE_URL`, `LLM_API_KEY`, `LLM_MODEL` | — | Provider credentials/model (e.g. Groq `qwen/qwen3.8-27b`) |
| `REMINDER_AFTER_MIN` | `60` | Minutes before the single reminder |
| `ESCALATE_AFTER_MIN` | `120` | Minutes after contact to escalate to humans |
| `POLL_INTERVAL_SEC` | `45` | NDR polling cadence |
| `RTO_COST_INR` | `175` | Assumed average RTO cost for savings math |

## Tests

```bash
cd backend
pytest tests/unit tests/integration -q          # fast suites (no network)
pytest tests/e2e -m live -q                     # live TMS sandbox (rate-limit aware)
```

The unit suite covers date/slot/pincode rules, NLU in all four languages, PII masking,
state transitions, idempotency-key stability and message safety. Integration tests mock the
TMS with `respx`: pagination, 429 + `Retry-After`, random 500s, timeouts, lost write
responses, duplicate writes, duplicate NDR events, concurrent conversation updates,
reminder/opt-out persistence, and tenant isolation.

## Evaluation endpoints (judge contract)

```bash
curl -X POST https://<host>/api/eval/conversations \
  -H 'Content-Type: application/json' \
  -d '{"awb":"<awb-in-your-tenant>","tms_api_key":"<your-key>"}'
# -> {"conversation_id":"...","messages":[{"text":"..."}]}

curl -X POST https://<host>/api/eval/conversations/<id>/messages \
  -H 'Content-Type: application/json' \
  -d '{"text":"<customer message>"}'
# -> {"messages":[{"text":"..."}]}   (TMS write-back already committed)
```

Requires `EVAL_ENABLED=true` (enabled on the deployed demo).

## Evaluation harness

```bash
cd backend
python ../scripts/eval_harness.py --mode local --limit 300        # simulated TMS, full 300
python ../scripts/eval_harness.py --mode live --limit 300 --keys-per-tenant 6   # real sandbox
```

Writes `docs/eval-report.md` with accuracy by language/reason/action, safety compliance,
latency and cost figures from the actual run.

## Demo instructions

1. Open `/ops`, log in, look at the Overview — real numbers from the live poller.
2. Open `/chat`, pick a demo NDR (all five failure reasons), chat in any of the four
   languages, confirm, and watch the TMS write-back land on the conversation timeline.
3. From the same conversation in the ops console, press **Take over** — the agent stops;
   send a manual message; press **Return to agent**.
4. Say `STOP` in the chat — the customer is opted out at the TMS and never messaged again.

## Live deployment & evaluator access

- **Public URL:** `https://dellivery-ndr-rescue-1fk7.onrender.com` (`/healthz`, `/chat`, `/ops`)
- **Operations Console (`/ops`):** Open `/ops` and sign in with `ADMIN_USER` (`admin`) and the environment `ADMIN_PASSWORD` shared out-of-band in submission notes (never stored in Git, logs, screenshots, or archives).
- **Deployment & Postgres migration runbook:** See `DEPLOYMENT.md` and `scripts/pg_backup_migrate.py`.

## Known limitations

- **TMS sandbox read-only final delivery:** Final delivery confirmation beyond scheduled re-attempts/actions cannot be observed in the sandbox; the dashboard labels scheduled outcomes explicitly (`Rescued ≠ Delivered`) and rejects pincodes outside the sandbox's serviceable whitelist.
- **Render Free tier expiration & spin-down:** Render Free Web Services sleep after 15 min idle (~30–60s cold start), and Render Free PostgreSQL expires 30 days after creation (~20 Jan 2027 UTC) unless upgraded (`Starter` $7/mo + managed DB) or migrated to Neon Free PostgreSQL via `scripts/pg_backup_migrate.py`.
