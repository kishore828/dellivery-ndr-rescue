# Deployment

## Status

- **Ready-to-deploy stage built and verified**: `.zcode-site/stage/` passed
  `zcode-site check` (`{"status":"live","httpStatus":200}`) with the full app,
  vendor deps (linux x86-64 wheels) and a self-contained `start.sh`.
- **The actual upload was blocked**: the ZCode Sites CLI rejected the sandbox's
  stored credentials (`UNAUTHENTICATED`), and no GitHub credentials exist in
  this environment either. Deploying therefore needs one interactive step by
  the user (see below). Everything is prepared so that step is a single
  command.

## One-command deploy (ZCode Sites)

After signing in to ZCode Sites in this environment:

```bash
node skills/site-deploy/scripts/zcode-site.mjs deploy \
  ndr-rescue/.zcode-site/stage --new --name "Dellivery NDR Rescue" \
  --prefix ndr-rescue
```

The stage serves on `$PORT` (3000): landing page at `/`, chat at `/chat`,
console at `/ops`, API + judge endpoints under `/api`. The app self-provisions
its TMS sandbox tenant on first boot — no secrets are packaged. Note: the
runtime's data directory is ephemeral across redeploys; within a running
deployment the SQLite DB (in `$DATA_DIR`) persists.

## Production-style deploy (Docker + Postgres)

```bash
cd ndr-rescue
docker compose up --build      # API on :8000, Postgres with a real volume
alembic upgrade head           # (inside the api container, if needed)
```

Set `DATABASE_URL`, `ADMIN_PASSWORD`, optionally `TMS_API_KEY`, `LLM_PROVIDER`
(+ `LLM_BASE_URL`/`LLM_API_KEY`/`LLM_MODEL`), `EVAL_ENABLED=true`.
Estimated monthly cost: ₹0 (sandbox) to ~₹400–900 (small VPS); LLM optional
($5–15); messaging ~₹300 at pilot volume. Cost per rescued shipment stays well
under the ₹10 target (see docs/metrics.md).

## Verification performed in this environment

`scripts/verify_app.sh` boots the real app with uvicorn and exercises it over
HTTP — **15/15 checks passed**, including against the live TMS sandbox:

- healthz, landing/chat/ops pages, ops login + overview + analytics
- chat demo start → Hinglish reschedule ask → confirm → **real TMS write**
- judge endpoint `POST /api/eval/conversations` with a fresh judge tenant
- Tamil address correction → confirm → **TMS shows the updated pincode**
- judge API key never appears in any response

## Local run

```bash
cd backend
pip install -r requirements.txt
alembic upgrade head
uvicorn app.main:app --port 8000        # http://localhost:8000
```

## Tests

```bash
cd backend
pytest tests/unit tests/integration -q     # 79 passed
pytest tests/e2e -m live -q                # 5 passed (real sandbox)
python ../scripts/eval_harness.py --mode local --limit 300   # 300/300
python ../scripts/eval_harness.py --mode live  --limit 300   # 300/300 (real TMS)
```
