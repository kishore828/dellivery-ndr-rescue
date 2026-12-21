# Deployment

## Production Blueprint (Render + Managed PostgreSQL)

The repository includes `render.yaml` and a production `Dockerfile` configured
with:
- `ENVIRONMENT=production` (enforces non-default `APP_SECRET` and `ADMIN_PASSWORD`)
- Managed PostgreSQL (`DATABASE_URL` via `psycopg` v3; `normalize_database_url()` automatically normalizes `postgres://`, `postgresql://`, and `postgresql+psycopg2://` to `postgresql+psycopg://` while preserving credentials and SSL/query parameters across SQLAlchemy and Alembic)
- Automatic Alembic migrations on boot (`alembic upgrade head && uvicorn ...`)
- Health check endpoint (`/healthz`, `/readyz`) and `/favicon.ico` (`200 OK`)
- `EVAL_ENABLED=true` for judge endpoints

### Deploy via Render Blueprint
1. Push repository to GitHub (`https://github.com/kishore828/dellivery-ndr-rescue`).
2. In Render Dashboard -> **New +** -> **Blueprint**, select the repository.
3. Provide optional `LLM_API_KEY` (Groq/Gemini) if hybrid LLM mode is desired.
4. Once live, verify externally with:
   ```bash
   python scripts/verify_judge_http.py --base-url https://<your-app-url> --record
   ```

## Docker Compose (PostgreSQL 16 + API)

```bash
cp .env.example .env
# Edit .env: set strong APP_SECRET, ADMIN_PASSWORD, and optional LLM_API_KEY
docker compose up --build -d
```

## Local Development Run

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

## Verification Performed

- **Public Deployment URL:** `https://dellivery-ndr-rescue-1fk7.onrender.com`
  - `/healthz`, `/readyz`, `/favicon.ico`: HTTP 200 backed by Render Managed PostgreSQL (`psycopg` v3).
  - External HTTP Judge Verification (`scripts/verify_judge_http.py --base-url https://dellivery-ndr-rescue-1fk7.onrender.com --record`): **5/5 checks passed** against live TMS sandbox (English negated reschedule, Hindi address + pincode serviceability, Tamil prepaid + STOP opt-out, zero raw API key logging).
  - Extended external HTTP checks: Hinglish synchronous reschedule (`REATTEMPT_SCHEDULED`), repeated confirmation idempotency, duplicate conversation start deduplication, invalid TMS key rejection (`401`), interactive `/api/chat/demo` flow, and authenticated `/api/ops/*` overview/shipments/analytics/brands (`10` seeded brands).
  - **Genuine Idle Cold-Start & Persistence Check:** After `1,416.9 s` (~23.6 min) of zero inbound traffic, `POST /api/eval/conversations/{id}/messages` woke the Render service cleanly in **`23,129 ms`** (`REATTEMPT_SCHEDULED` written synchronously from persisted `AWAITING_CUSTOMER` state), followed by a **`363 ms`** warm request on the persisted `OPTED_OUT` conversation (`{"messages": []}`).
  - Playwright live Render browser checks: desktop (`1440×900`) and mobile (`390×844`) across `/`, `/chat`, `/ops` (Overview, Inbox, Analytics, Brand Config) -> **12/12 viewports with zero horizontal overflow, 0 console errors, 0 page errors**.
- **Unit + Integration Suite:** `pytest tests/unit tests/integration -q` -> **116 passed, 0 skipped** (includes restart persistence & `/favicon.ico` checks).
- **Live TMS Sandbox E2E:** `pytest tests/e2e -m live -q` -> **5 passed**.
- **PostgreSQL 17 Migration/Backup/Rollback Test:** Verified `scripts/pg_backup_migrate.py` backup (`snapshot.json` + `pg_dump`), Alembic target migration, 13-table parity verification, and `--restore-only --replace` rollback.

## Current Hosting Status, Expiration & Upgrade Plan

- **Live deployment:** `https://dellivery-ndr-rescue-1fk7.onrender.com` (Render Blueprint `render.yaml`, Docker Web Service + Managed PostgreSQL, Groq `qwen/qwen3.8-27b` active, `EVAL_ENABLED=true`).
- **Render Free PostgreSQL expiration policy:** Render Free PostgreSQL instances expire **30 days** after creation (with a 14-day grace period to upgrade before permanent deletion). For the 21 December 2026 UTC deployment, the 30-day mark falls around **20 January 2027 UTC** (confirm exact timestamp in Render Dashboard -> `ndr-rescue-db`), which is **before 31 January 2027**.
- **Recommended free long-lived PostgreSQL target (through 31 Jan 2027+):**
  - **Neon Free Tier (`neon.tech`):** No 30-day deletion/expiry limit, 1 GB storage per project, 100 CU-hours/month compute, and automatic compute scale-to-zero wake-up (~500 ms–1 s) on query — avoiding Supabase Free's 7-day inactivity hard-pause that requires manual dashboard restoration. `normalize_database_url()` automatically adapts Neon `postgresql://...?sslmode=require` strings to `postgresql+psycopg://`.
- **Render Free Web Service cold-start & scheduler risks (supported options):**
  - Render Free Web Services spin down after **15 minutes** without inbound traffic (~30–60s cold boot on next request), pausing the in-process poller/reminder loop while asleep. Because `ReminderJob`, `ActionExecution`, `OptOut`, and `PollCursor` are persisted in PostgreSQL, due reminders and pending actions catch up when woken/restarted.
  - **Supported elimination of spin-down:** Upgrade the Render Web Service to the **Starter ($7/month)** compute tier (24/7 uptime, no idle sleep) only when approved by the project owner.
- **Secure evaluator `/ops` dashboard access:**
  - Evaluators navigate to `https://<host>/ops` and authenticate with `ADMIN_USER` (`admin`) and the Render-generated `ADMIN_PASSWORD` supplied out-of-band in submission notes (or via `POST /api/ops/login` -> HMAC-signed `ops_session` cookie). `ADMIN_PASSWORD` is never committed to Git, screenshots, docs, or ZIP archives.

## Safe PostgreSQL Migration, Backup & Rollback (`scripts/pg_backup_migrate.py`)

```bash
# 1. Back up source Postgres (snapshot.json + pg_dump archive when pg_dump is installed),
#    run `alembic upgrade head` on target (e.g. Neon), transfer rows, and verify 13-table parity:
python scripts/pg_backup_migrate.py \
  --source-url "$SOURCE_DATABASE_URL" \
  --target-url "$TARGET_DATABASE_URL" \
  --backup-dir ./pg_backup_$(date +%Y%m%d)

# 2. Switch Render Web Service `DATABASE_URL` env var to $TARGET_DATABASE_URL and verify /healthz.
#    Source DB remains completely untouched for instant zero-data-loss rollback.

# 3. Restore/rollback from verified snapshot if ever needed:
python scripts/pg_backup_migrate.py \
  --restore-only ./pg_backup_YYYYMMDD/snapshot.json \
  --target-url "$ROLLBACK_DATABASE_URL" \
  --replace
```
