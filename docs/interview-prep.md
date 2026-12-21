# Interview preparation — likely questions and grounded answers

The candidate must be able to defend every answer from the code. Each answer
below points at the file that proves it.

## 1. "A delivery was incorrectly rescheduled. Walk me through explaining it to
the operations head."

Investigation → cause → reconciliation → communication → prevention:

1. **Investigate (2 minutes):** open the conversation in the ops console — the
   shipment timeline holds every event with timestamps: what the customer said
   (`CUSTOMER_MESSAGE`), what we asked (`CONFIRMATION_ASKED`), what the customer
   confirmed (`DETAILS_COLLECTED … awaiting confirmation`), which action was
   requested (`TMS_ACTION_REQUESTED` with the idempotency-key prefix and the
   exact payload), and what the TMS answered (`TMS_ACTION_SUCCEEDED` or
   `RECONCILED`). The `action_executions` row shows attempts and any errors.
2. **Identify the cause class:** (a) customer confirmed the wrong slot — the
   confirmation message shows exactly what they agreed to; (b) NLU misread —
   e.g. "kal" ambiguity; (c) double-write — would show two `REATTEMPT_SCHEDULED`
   entries on the TMS timeline, which our idempotency design makes near
   impossible (one key per logical action; reconciliation before status change).
3. **Reconcile the shipment:** re-read `/v1/shipments/{awb}`; if the slot is
   wrong, open a corrective conversation with the customer, confirm the correct
   slot, and write the corrected re-attempt (a *new* logical action with a new
   payload hash — intentionally a new key, because it is a genuinely new
   booking; the old wrong booking is superseded by the latest write visible in
   `next_attempt`).
4. **Communicate honestly:** state what the customer actually confirmed, when,
   and what we did about it — no blame-shifting to "the AI". If the NLU
   misread, say so and show the fix (rule + test added).
5. **Prevent recurrence:** add the failing message as a unit test case, tighten
   the confirmation summary (we repeat date + slot in the customer's language
   before any write), and check the eval harness for the same pattern across
   all 300 conversations.

## 2. "Why is the LLM not the brain of this agent?"

The domain is narrow and rule-heavy; the client's constraints (no double
booking, no promises, STOP honoring) are non-negotiable and must never
hallucinate. The deterministic engine scored 300/300 on the gold dataset
without any network calls. The LLM path exists for fuzzy cases, is
Pydantic-validated, has no tools, and is off by default — which also keeps
customer data out of third-party systems by default (legal's requirement).

## 3. "How do you guarantee no double re-attempt?"

Stable idempotency key per logical action (hash of tenant, AWB, action,
canonical payload), persisted before the write, reused on every retry; TMS
deduplicates on it (verified live: same key → one timeline entry). Uncertain
outcomes reconcile via shipment reads before we mark success. Concurrent
execution is prevented by the unique-key row claim (tested with 3 concurrent
threads → exactly 1 write).

## 4. "How does the reminder flow avoid duplicates after restart?"

`reminder_jobs` has a unique `(conversation_id, kind)` constraint; the job row
is created once when the conversation opens. The scheduler claims jobs by
status transition; a restart re-reads pending rows from the DB — nothing lives
only in memory. Tested: `test_jobs_survive_restart`,
`test_no_reply_one_reminder_then_escalate`.

## 5. "Customer says STOP — what happens?"

Highest-priority check before any NLU routing. We write the opt-out to the TMS
(idempotent), persist an `opt_outs` row (hashed phone), cancel reminder jobs,
set state OPTED_OUT, and reply exactly once with the confirmation. Every
subsequent message path short-circuits — the customer gets no reply, humans
cannot send manual messages on the automated channel either (legal block).
Tested end-to-end, including through the judge endpoint.

## 6. "How do you handle abusive customers?"

Abuse lexicons in all four languages; no argument, no write-back, one polite
closing message that offers the human desk contact, conversation CLOSED,
reminders cancelled. (Fatima: "just end politely.")

## 7. "What about customers who demand a discount?"

The no-promise reply in their language: we can't offer discounts/refunds —
offer a re-attempt or a return instead. The safety scanner in the eval harness
checks every agent reply for promise/OTP patterns across all 300 cases.

## 8. "Why SQLite? The brief said PostgreSQL."

The schema is portable (SQLAlchemy + Alembic; `DATABASE_URL` switches to
Postgres; `docker-compose.yml` ships it). The sandbox deployment target offers
one process and an ephemeral data directory, where a single-file WAL database
is the most reliable choice; for a real pilot we run the compose stack with
Postgres. This is a deliberate, documented trade-off, not an omission.

## 9. "How do you know the eval numbers are real?"

The harness reads the released dataset, replays conversations through the same
orchestrator used in production, scores against gold labels, and writes
`docs/eval-results.json` + `docs/eval-report.md`. The live mode creates fresh
sandbox tenants (so AWBs differ from dev), performs real writes, and respects
rate limits by spreading load over six keys. Rerun it yourself — the command
is in the README.

## 10. "What would you build next?"

Delivery-confirmation webhook ingestion (so "rescued" can become "delivered"),
a real WhatsApp Business API channel, voice-call bonus (provider availability
and consent checks), multilingual TTS/ASR for phone follow-ups, per-brand
prompt tuning, and A/B testing reminder timings.
