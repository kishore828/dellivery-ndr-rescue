# Deployment

## Live Cloud Topology (Render Web Service + Supabase PostgreSQL)

The public application at **https://dellivery-ndr-rescue-1fk7.onrender.com** runs
a single FastAPI + static SPA Docker service on **Render** backed by **Supabase
PostgreSQL 17.12** via its IPv4-compatible **Session Pooler**:

- `ENVIRONMENT=production` (enforces non-default `APP_SECRET` and `ADMIN_PASSWORD`)
- `DATABASE_URL` connected to Supabase IPv4 Session Pooler (`aws-0-eu-central-1.pooler.supabase.com:5432`, `?sslmode=require`), auto-normalized to `postgresql+psycopg://` (`psycopg` v3) across SQLAlchemy and Alembic by `normalize_database_url()`
- Automatic Alembic migrations (`0002_add_ai_latency_and_landmark`, 14 tables total)
- `EVAL_ENABLED=true` for judge evaluation endpoints (`/api/eval/conversations`)
- Hybrid NLU enabled (`LLM_PROVIDER=groq`, `LLM_MODEL=qwen/qwen3.8-27b`)
- Health, readiness, and static icon checks (`/healthz`, `/readyz`, `/favicon.ico`)

### Passwordless Evaluator Operations Console Access (`/ops`)
Because the competition portal provides no separate administrator credential
field, **evaluators do not need any admin password**:
1. Open **https://dellivery-ndr-rescue-1fk7.onrender.com/ops**.
2. Click **`Explore Demo Dashboard`** (`POST /api/ops/demo-login`).
3. An HMAC-signed `ops_session` cookie scopes the session strictly to an isolated
   synthetic sandbox tenant (`tnt_eval_demo`) with seeded shipments across all
   10 brands, 4 languages, and 5 NDR failure reasons. Evaluators can test live
   search/filters, audit timelines, human takeover, manual messaging, release to
   AI, analytics, and isolated demo brand config without exposing production
   credentials, TMS keys, or judge tenant data.

---

## Uptime & Keep-Alive Configuration (Through 31 January 2027)

- **Why Supabase Free:** No 30-day database expiration (unlike Render Free Postgres)
  and no monthly CU-hour cap; pauses only after 7 days of zero DB activity.
- **Session Pooler Requirement:** Direct Supabase hosts (`db.<ref>.supabase.co`)
  are IPv6-only on Free tier, whereas Render egress is IPv4-only; using Supabase's
  IPv4 **Session Pooler** (`port 5432`, `?sslmode=require`) ensures reliable
  IPv4 connectivity and full SQLAlchemy/Alembic prepared-statement support.
- **External Keep-Alive (`cron-job.org`):** A `GET https://dellivery-ndr-rescue-1fk7.onrender.com/healthz`
  ping every **12 minutes (`*/12 * * * *`)** prevents both Render's 15-minute idle
  spin-down and Supabase's 7-day inactivity pause while remaining within Render's
  750 free workspace hours/month when this is the sole active Free Web Service.

---

## Safe PostgreSQL Migration, Backup & Rollback (`scripts/pg_backup_migrate.py`)

```bash
# 1. Back up source Postgres (portable snapshot.json + optional pg_dump), run Alembic
#    `upgrade head` on target, copy rows in FK order, and verify 13-table parity:
python scripts/pg_backup_migrate.py \
  --source-url "$SOURCE_DATABASE_URL" \
  --target-url "$TARGET_DATABASE_URL" \
  --backup-dir ./pg_backup_$(date +%Y%m%d)

# 2. Update Render `DATABASE_URL` and verify /healthz returns {"status":"ok","db":true}.
#    Source DB remains untouched for instant zero-data-loss rollback.

# 3. Restore from verified snapshot if rollback is ever needed:
python scripts/pg_backup_migrate.py \
  --restore-only ./pg_backup_YYYYMMDD/snapshot.json \
  --target-url "$ROLLBACK_DATABASE_URL" \
  --replace
```

---

## Docker Compose & Local Development

### Docker Compose (API + PostgreSQL 16)
```bash
cp .env.example .env
# Edit .env: set strong APP_SECRET, ADMIN_PASSWORD, and optional LLM_API_KEY
docker compose up --build -d
```

### Local Development Run
```bash
cd backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
export APP_SECRET=$(python -c "import secrets; print(secrets.token_hex(32))")
export ADMIN_PASSWORD="your-strong-password"
export EVAL_ENABLED=true
alembic upgrade head
uvicorn app.main:app --port 8000
```

---

## Verification Performed

- **Public Deployment URL:** `https://dellivery-ndr-rescue-1fk7.onrender.com` (Render Web Service + **Supabase PostgreSQL 17.12**, Groq `qwen/qwen3.8-27b`, `/healthz` + `/readyz` + `/favicon.ico` HTTP 200).
- **Live Supabase Database Writes:** Verified active rows created directly by Render in Supabase (`tenants`, `brands`, `shipments`, `conversations`, `messages`, `opt_outs`, `action_executions`, `reminder_jobs`).
- **External HTTP Judge Verification (`scripts/verify_judge_http.py --base-url https://dellivery-ndr-rescue-1fk7.onrender.com --record`):** **5/5 checks passed** against live TMS sandbox, plus Hinglish contract verification (`{"conversation_id", "messages"}` / `{"messages"}`), duplicate-start deduplication, and repeated-confirmation idempotency.
- **Unauthenticated Playwright Browser Verification:** Fresh browser context (no admin password) across desktop (`1440×900`) and mobile (`390×844`) for `/`, `/chat`, and `/ops` **`Explore Demo Dashboard`** (Overview, Inbox search/filter, Timeline, Takeover -> Manual Message -> Release to AI, Analytics, isolated Brand Config) -> **0 console errors, 0 page errors, 0 horizontal overflow**.
- **Genuine Idle Cold-Start Check:** Measured **`23,129 ms`** cold-start wake latency after `1,416.9 s` idle (vs `363 ms` warm) prior to enabling `cron-job.org` keep-alive, with persisted pending confirmation and opt-out state preserved across wake.
- **Unit + Integration Suite:** `pytest tests/unit tests/integration -q` -> **117 passed, 0 skipped**.
- **Live TMS Sandbox E2E:** `pytest tests/e2e -m live -q` -> **5 passed**.
