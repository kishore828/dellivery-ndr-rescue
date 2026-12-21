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

- **Unit + Integration Suite:** `pytest tests/unit tests/integration -q` -> **114 passed, 0 skipped**
- **Live TMS Sandbox E2E:** `pytest tests/e2e -m live -q` -> **5 passed**
- **Local PostgreSQL 17 Verification:** Fresh `initdb`/`pg_ctl` cluster, `DATABASE_URL="postgres://..." alembic upgrade head`, `ENVIRONMENT="production"` FastAPI startup, `/healthz`, and restart persistence verified.
- **External HTTP Judge Verification (`scripts/verify_judge_http.py`):** **5/5 checks passed** against live TMS sandbox (English negated reschedule, Hindi address + pincode serviceability, Tamil prepaid + STOP opt-out, zero raw API key logging).
- **Playwright Browser Verification:** Desktop (`1440×900`) and mobile (`390×844`) across `/`, `/chat`, `/ops` (Overview, Inbox, Conversation Takeover/Manual/Release, Analytics, Brand Config) -> **0 console errors, 0 page errors**, zero horizontal overflow on mobile.

## Current Hosting Status

- Local container/HTTP/DB verification is complete and passing.
- Public cloud hosting upload is pending hosting provider account credentials
  (Render / Railway / Fly / HF Spaces) — no paid infrastructure was purchased
  and no temporary tunnels were used.
