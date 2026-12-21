# Interview preparation — likely questions and grounded answers

Each answer points directly to the verified implementation.

## 1. "A delivery was incorrectly rescheduled. Walk me through explaining it to the operations head."

1. **Investigate (2 minutes):** open the conversation in `/ops` — the shipment
   timeline holds every event with timestamps (`CUSTOMER_MESSAGE`,
   `CONFIRMATION_ASKED`, `DETAILS_COLLECTED`, `TMS_ACTION_REQUESTED` with the
   idempotency-key prefix, `TMS_ACTION_SUCCEEDED` or `TMS_ACTION_RECONCILED`).
2. **Identify cause class:** customer confirmed wrong slot, NLU misread
   (negation/correction), or duplicate write (prevented by per-action SHA-256
   idempotency keys in `app/tms/actions.py`).
3. **Reconcile & fix:** read `/v1/shipments/{awb}`, contact customer to confirm
   the corrected date/slot, and execute a new logical action (distinct payload
   hash -> new idempotency key).
4. **Prevent recurrence:** add the utterance to unit tests (`test_security_reliability.py`)
   and hidden evals, verify hybrid LLM + negation rules, and re-run `eval_harness.py`.

## 2. "How does your hybrid AI + deterministic architecture work?"

- **Deterministic logic owns every business decision & constraint** (`rules.py`,
  `orchestrator.py`, `actions.py`): IST date window (`today..+3d`), Sunday
  rejection, passed-slot cutoffs (`morning<12:00`, `afternoon<17:00`,
  `evening<21:00` IST), 6-digit pincode + live TMS serviceability check, explicit
  confirmation, brand `allowed_actions`, STOP/opt-out permanence, and idempotent
  TMS writes.
- **Configured LLM (`llm.py`, tested with Groq `qwen/qwen3.8-27b`) refines
  NLU** not only on `"other"` but also whenever `nlu.py` detects conflicting
  signals, negations, or low confidence. Output is strictly Pydantic-validated
  (`LlmSuggestion`), uncertain outputs trigger a clarification question rather
  than guessing a TMS write, and 429/timeout/5xx falls back cleanly to the
  deterministic engine.

## 3. "How do you protect PII before external LLM calls and in logs?"

`app/safety/masking.py` implements `mask_text_for_ai` and
`mask_for_ai_with_check`: customer names, phone numbers, emails, flat/house
numbers, building/street names, landmarks, cities, pincodes, UPI/card numbers,
and order/AWB IDs are replaced with typed placeholders (`[NAME]`, `[PHONE]`,
`[FLAT]`, `[ADDRESS]`, `[LANDMARK]`, `[CITY]`, `[PINCODE]`, `[PAYMENT]`, `[ID]`)
before any external HTTP request. If `mask_for_ai_with_check` detects any
unmasked sensitive pattern, the external LLM call is blocked (`AI_PRIVACY_FALLBACK`)
and local deterministic processing is used. `mask_text_for_log` and
`redact_secrets` scrub logs and timelines. Verified via HTTP interception tests
in `TestPhase2Masking`.

## 4. "What happens when a customer says STOP — even during human takeover?"

In `orchestrator.py`, STOP / semantic opt-out detection (`"STOP"`, `"Stop
messaging me"`, `"I do not want any more messages"`, Hindi/Hinglish/Tamil/Tanglish
equivalents) executes **before** the `HUMAN_TAKEOVER` silence guard and state
checks (`RESOLVED`, `ESCALATED`, `AWAITING_CONFIRMATION`, etc.). We persist
`conv.opted_out=True`, `shipment.opted_out=True`, `state=OPTED_OUT`,
`human_takeover=False`, upsert `models.OptOut` (hashed phone), and cancel all
pending `ReminderJob`s **before** calling TMS `POST /v1/shipments/{awb}/opt-out`.
Even if the TMS call fails, local opt-out remains permanently enforced, future
inbound/outbound/manual ops messages are blocked, and new NDRs for opted-out
customers in the same tenant are suppressed.

## 5. "How do you reduce duplicate re-attempts and keep TMS writes reliable?"

- `idempotency_key_for(tenant_id, awb, action_type, payload)` computes a
  deterministic SHA-256 key stored in `action_executions` with a unique index.
- Concurrent confirmations hit an `IntegrityError` claim guard and reuse the
  existing execution row.
- Lost responses/5xx/timeouts reconcile by calling `GET /v1/shipments/{awb}`
  (checking `next_attempt`, `address` including `line1` + `pincode` + `landmark`
  + `city`, `payment_mode`, `status`, `opted_out`) before retrying with the
  exact same `Idempotency-Key`.
- `RateLimiterRegistry` enforces 30 req/min/key across threads AND across
  multiple backend worker processes via an `fcntl.flock`-synchronized shared window.

## 6. "How do you know your evaluation numbers are honest and generalize?"

We evaluate separately on:
1. Original 300 supplied conversations (`evals/sample_conversations.jsonl`): **300/300** local & **300/300** live sandbox.
2. Independently authored 160-conversation hidden dev suite (`evals/hidden_dev_conversations.jsonl`) covering 24 adversarial categories across en/hi/hinglish/ta: **160/160** local, **160/160** local + Groq LLM, **155/160** live sandbox.
3. Completely untuned 60-conversation holdout split (`evals/hidden_holdout_conversations.jsonl`): **59/60 (98.3%)** local & local+Groq, **57/60 (95.0%)** live sandbox — genuine failures (`HOLD033` and live unserviceable sandbox pincodes) are reported as-is in `docs/eval-report.md`.
4. Exact HTTP judge endpoint verification (`scripts/verify_judge_http.py`): **5/5** checks passing against live TMS sandbox.
