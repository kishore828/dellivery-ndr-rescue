# Deployment

## Production Blueprint (Render + Managed PostgreSQL)

The repository includes `render.yaml` and a production `Dockerfile` configured
with:
- `ENVIRONMENT=production` (enforces non-default `APP_SECRET` and `ADMIN_PASSWORD`)
- Managed PostgreSQL (`DATABASE_URL` via `psycopg` v3; `normalize_database_url()` automatically normalizes `postgres://`, `postgresql://`, and `postgresql+psycopg2://` to `postgresql+psycopg://` while preserving credentials and SSL/query parameters across SQLAlchemy and Alembic)
- Automatic Alembic migrations on boot (`alembic upgrade head && uvicorn ...`)
- Health check endpoint (`/healthz`, `/readyz`)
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
  - `/healthz` and `/readyz`: HTTP 200 (`{"status":"ok","db":true,"eval_enabled":true}`) backed by Render Managed PostgreSQL (`psycopg` v3).
  - External HTTP Judge Verification (`scripts/verify_judge_http.py --base-url https://dellivery-ndr-rescue-1fk7.onrender.com --record`): **5/5 checks passed** against live TMS sandbox (English negated reschedule, Hindi address + pincode serviceability, Tamil prepaid + STOP opt-out, zero raw API key logging).
  - Extended external HTTP checks: Hinglish synchronous reschedule (`REATTEMPT_SCHEDULED`), repeated confirmation idempotency (single timeline write), duplicate conversation start deduplication, invalid TMS key rejection (`401`), interactive `/api/chat/demo` flow, and authenticated `/api/ops/*` overview/shipments/analytics/brands (`10` seeded brands, matching shipment/conversation denominators).
  - Playwright live Render browser checks: desktop (`1440×900`) and mobile (`390×844`) across `/`, `/chat`, `/ops` (Overview, Inbox, Analytics, Brand Config) -> **12/12 viewports with zero horizontal overflow** (1 expected `404` for `/favicon.ico`; 0 app JS/runtime errors).
- **Unit + Integration Suite:** `pytest tests/unit tests/integration -q` -> **114 passed, 0 skipped**
- **Live TMS Sandbox E2E:** `pytest tests/e2e -m live -q` -> **5 passed**
- **Local PostgreSQL 17 Verification:** Fresh `initdb`/`pg_ctl` cluster, `DATABASE_URL="postgres://..." alembic upgrade head`, `ENVIRONMENT="production"` FastAPI startup, `/healthz`, and restart persistence verified.

## Current Hosting Status & Free-Tier Limits

- Publicly deployed and externally verified at `https://dellivery-ndr-rescue-1fk7.onrender.com` using Render Blueprint (`render.yaml`, Docker Web Service + Managed PostgreSQL, Groq `qwen/qwen3.8-27b` active).
- **Render free-tier caveats (for longevity through 31 January 2027):**
  - Free Web Services spin down after ~15 minutes of inactivity (causing ~30–60s cold starts on wake and pausing the background scheduler loop while asleep; persisted Postgres jobs resume on wake).
  - Render Free PostgreSQL databases expire 30 days after creation unless upgraded to a paid tier or pointed to a long-lived external Postgres host via `DATABASE_URL`.
