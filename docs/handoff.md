# Handoff — for the laptop coding agent

## What this is

`ndr-rescue/` is the upgraded Dellivery NDR Rescue pilot (India AI Open Round 2,
FDE Build): FastAPI backend, responsive static SPA frontend (customer chat +
operations console), reliable TMS sandbox integration with idempotent writes,
hybrid multilingual NLU (en/hi/hinglish/ta + Tanglish) with configurable
Groq/Gemini/OpenAI-compatible LLM refinement, full PII privacy boundary,
judge eval endpoints, 520-conversation evaluation suite (300 original + 160
hidden dev + 60 untuned holdout), Alembic migrations (SQLite + PostgreSQL),
and comprehensive automated tests.

## Repository state

- Git history starts from the verified `tot2` baseline import (`d2f32f9`) —
  the original remote container `.git` history was absent from the delivered
  `tot2.zip` archive — followed by genuine incremental commits for all fixes.
- No secrets committed: `.env.example` has placeholders only; production rejects
  empty/default `APP_SECRET` or `ADMIN_PASSWORD="demo-admin"`.

## How to run locally

```bash
cd ndr-rescue/backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
export APP_SECRET=$(python -c "import secrets; print(secrets.token_hex(32))")
export ADMIN_PASSWORD="your-strong-local-password"
export EVAL_ENABLED=true
# Optional hybrid LLM:
# export LLM_PROVIDER=groq LLM_BASE_URL=https://api.groq.com/openai/v1 LLM_MODEL=qwen/qwen3.8-27b LLM_API_KEY=...
alembic upgrade head
uvicorn app.main:app --port 8000
```

- Chat demo: http://localhost:8000/chat (creates a real NDR in the TMS sandbox)
- Ops console: http://localhost:8000/ops (login with `admin` / `$ADMIN_PASSWORD`)
- The app self-provisions a TMS sandbox tenant when `TMS_API_KEY` is unset.

## How to reproduce tests and evaluations

```bash
cd backend
pytest tests/unit tests/integration -q        # 114 passed, 0 skipped (no network)
pytest tests/e2e -m live -q                   # 5 passed (real TMS sandbox)

cd ..
python scripts/eval_harness.py --mode local --suite all --fresh
python scripts/eval_harness.py --mode live  --suite original
python scripts/verify_judge_http.py --base-url http://localhost:8000 --record
```

The harness preserves prior suite/mode entries in `docs/eval-results.json` and
renders the combined `docs/eval-report.md`.

## Deployment

- `normalize_database_url()` converts `postgres://`, `postgresql://`, and
  `postgresql+psycopg2://` URLs to `postgresql+psycopg://` for both SQLAlchemy
  and Alembic, while preserving credentials and SSL/query parameters.
- Tested locally against fresh Postgres 17 (`alembic upgrade head`, app boot,
  `/healthz`, and restart persistence).
- `render.yaml` provides a 1-click Render Blueprint (Docker Web Service +
  Managed Free PostgreSQL).
- `docker-compose.yml` runs the API + PostgreSQL 16 with Alembic migrations.
- Set `ENVIRONMENT=production`, `APP_SECRET`, `ADMIN_PASSWORD`, `DATABASE_URL`,
  `EVAL_ENABLED=true`, and optional `LLM_PROVIDER` / `LLM_API_KEY`.

## Known gaps / honest limitations

1. **Render free-tier hosting limits** — live deployment at
   `https://dellivery-ndr-rescue-1fk7.onrender.com` uses Render Free Web
   Service (15-min idle sleep with cold start) and Render Free PostgreSQL
   (30-day database expiration unless upgraded or pointed to an external
   persistent Postgres host before 31 January 2027).
2. **HOLD033 Friday behavior** — `HOLD033` runs on simulated Friday (`weekday=4`)
   where Hindi `"परसों"` (`+2` days) resolves to Sunday, so the deterministic
   safety rule blocks Sunday scheduling as designed; on serviceable weekdays it
   resolves and confirms `reattempt`.
3. **Outbound voice calling bonus** — not implemented; no authorized sandbox
   telephony number or voice provider credentials are present.
4. **Live TMS pincode whitelist** — the public sandbox returns `serviceable=false`
   for pincodes outside its fixed demo list (`110016`, `400013`, `560038`, etc.),
   causing 5/160 hidden-dev and 3/60 holdout cases with other pincodes to reject
   as unserviceable in live mode (classified separately as `tms_unserviceable_pincode`).
