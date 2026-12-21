# Architecture

## System flow

```
TMS webhook (POST /api/webhooks/tms) ─┐
                                      ├─► Ingestion ─► Dedup (unique ndr_id/tenant)
TMS polling (asyncio loop, all pages) ┘                    │
                                                           ▼
                                              Conversation orchestrator
                                              (persistent state machine)
                                                           │
        Customer chat (/chat mobile web) ──► /api/chat ────┤
                                                           ▼
                      NLU: deterministic multilingual parser (always on)
                      + optional LLM refinement (validated, untrusted)
                                                           │
                                                           ▼
                                    Business rules (IST dates, Sunday,
                                    slots, 6-digit pincode + serviceability)
                                                           │
                                                           ▼
                        Action executor (stable Idempotency-Key,
                        retry-with-same-key, read-back reconciliation)
                                                           │
                                                           ▼
                                                      TMS sandbox
                                                           │
        Scheduler (reminders → exactly one → escalation) ──┤
        Ops console (/ops, 5 pages, takeover, analytics) ──┘
```

## Modules

| Path | Responsibility |
| --- | --- |
| `app/tms/client.py` | TMS HTTP client: bearer auth, retries with exponential backoff + jitter, 429 + Retry-After, per-thread httpx clients |
| `app/tms/ratelimit.py` | Shared per-key sliding-window limiter (30 req/min) with a threading lock — correct across workers |
| `app/tms/actions.py` | Idempotent action executor + reconciliation + shipment sync |
| `app/ingest/poller.py` | NDR ingestion: webhook receiver + paginated polling, `ndr_id` dedup |
| `app/conversation/orchestrator.py` | State machine, message flow, business routing, reminders, takeover |
| `app/conversation/nlu.py` | Deterministic NLU: language detection (en/hi/hinglish/ta), intent, entities (dates, slots, pincodes, addresses) |
| `app/conversation/rules.py` | IST date resolution (today..+3, no Sundays), slot normalization, pincode validation + serviceability cache |
| `app/conversation/replies.py` | Multilingual reply templates (no promises of discounts/refunds; official payment links only) |
| `app/conversation/llm.py` | LLM provider abstraction: `zai` CLI / OpenAI-compatible / none; Pydantic-validated suggestions; usage accounting |
| `app/safety/masking.py` | PII masking for AI prompts, logs and API responses; phone hashing for opt-outs |
| `app/ops/analytics.py` | Dashboard metrics — real SQL queries, definitions included in responses |
| `app/api/routes_*.py` | Chat API, ops API, webhook, judge eval endpoints (exact contract) |
| `app/scheduler.py` | In-process asyncio loops: poll, reminder/escalation jobs, webhook registration |

## Key decisions

1. **Deterministic core + optional LLM.** The NDR domain is narrow and the client
   demands reliability ("the TMS is slow and sometimes fails"). The rules engine
   handles 100% of the 300 sample conversations offline; the LLM refines ambiguous
   messages when configured, but every suggestion is Pydantic-validated and can
   never execute anything by itself.
2. **Idempotency keys derived from business content**
   (`sha256(tenant|awb|action|canonical payload)`), not random UUIDs: the same
   logical action keeps its key across restarts and retries, so the TMS can
   deduplicate even when a write succeeds but the response is lost.
3. **SQLite by default, Postgres via one env var.** The reference deployment
   target (single-process sandbox with an ephemeral data dir) makes SQLite/WAL the
   most reliable choice; `docker-compose.yml` ships real Postgres and the schema is
   portable (no SQLite-only column types; batch migrations enabled).
4. **Polling as the source of truth, webhook as accelerator.** Karan's warning:
   "there's a webhook but honestly it drops events sometimes, so poll anyway."
5. **One process, DB-backed jobs.** Reminders and escalations live in
   `reminder_jobs` with a unique `(conversation_id, kind)` constraint — restarts
   cannot duplicate reminders, and a crashed worker resumes cleanly.
