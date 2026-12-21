# Handoff — for the laptop coding agent

## What this is

`ndr-rescue/` is the complete Dellivery NDR Rescue pilot (India AI Open Round 2,
FDE Build): FastAPI backend, static SPA frontend (customer chat + ops console),
TMS sandbox integration with idempotent writes, multilingual conversation agent
(en/hi/hinglish/ta), judge eval endpoints, evaluation harness, docs and tests.

## Repository state

- Git history is real and incremental (6+ commits, `git log --oneline`).
- Working tree at the final commit is the submission; `git status` clean.
- No secrets committed: `.env.example` has placeholders; the dev sandbox key
  used during testing lives OUTSIDE the repo (`/home/z/my-project/dellivery_work/
  sandbox_keys.json`) and must NOT be committed.

## How to run locally

```bash
cd ndr-rescue/backend
python -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt respx pytest
alembic upgrade head            # or just start the app; startup creates schema
uvicorn app.main:app --port 8000
```

- Chat demo: http://localhost:8000/chat (creates a real NDR in the TMS sandbox)
- Ops console: http://localhost:8000/ops (admin / demo-admin by default)
- The app self-provisions a TMS sandbox tenant when `TMS_API_KEY` is unset.

## How to reproduce tests

```bash
pytest tests/unit tests/integration -q      # 79 passed, no network
pytest tests/e2e -m live -q                 # 5 passed, real TMS sandbox
python ../scripts/eval_harness.py --mode local --limit 300    # 300/300
python ../scripts/eval_harness.py --mode live  --limit 300    # 300/300, ~3 min
```

The harness writes `docs/eval-report.md` + `docs/eval-results.json`.

## Deployment

`.zcode-site/stage/` is verified (`zcode-site check` → live/200) and ready;
deployment needs the user to (re)authenticate ZCode Sites, then one command —
see `DEPLOYMENT.md`. Docker Compose with Postgres is the production-style
alternative.

## Areas that need review / known gaps

1. **GitHub publishing** — no credentials in this environment; create the repo
   and push (repo bundle included: `download/ndr-rescue-repo.bundle`).
2. **Public URL** — blocked by the same credentials issue; the stage deploys
   verbatim once authenticated.
3. **SyntaxWarnings** on `nlu.py` string escapes (`\s` in non-raw strings) —
   cosmetic; convert the `_iw(...)` word lists to raw strings if desired.
4. **The Sunday-window test** is skipped when today+3 doesn't reach a Sunday.
5. **Ephemeral `$DATA_DIR` on ZCode Sites** — demo DB resets on redeploy;
   documented in DEPLOYMENT.md / walkthrough §10.
6. **LLM path** ships but defaults to the deterministic engine; if you enable
   `LLM_PROVIDER=zai|openai_compat`, re-run the harness and eyeball a few
   conversations.
7. **Voice-call bonus** was evaluated and deliberately not implemented
   (documented decision: no authorized test number in sandbox; core
   reliability prioritized).

## Safety notes for continuing development

- Never commit real TMS keys or `.env`; the opt-out, masking and promise rules
  are covered by tests — keep them green.
- The judge endpoints are gated by `EVAL_ENABLED` and per-IP limits; do not
  remove the gate for production.
- When changing NLU regexes, re-run `scripts/nlu_smoke.py` and the harness.
