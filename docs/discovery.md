# Dellivery NDR Rescue — Discovery document

**Client:** Ritu Malhotra, Head of Last-Mile Operations, Dellivery · **Pilot:** 5 days
**Prepared by:** Forward Deployed Engineer · **Date:** 21 December 2026 · *Page 1 of 2*

## Business problem

~18% of Dellivery's cash-on-delivery shipments fail the first attempt. The 40-person NDR
desk in Gurugram calls customers from a spreadsheet: they reach ~35% of customers, usually
after the courier has already flagged the shipment for return. 31% of pilot-brand shipments
end in RTO; every RTO costs the brand INR 150–200 in two-way freight, and brands are
leaving over it. The desk has no visibility per shipment and no way to fix addresses or
collect payments before the return decision is made.

## Stakeholders and users

- **Ritu (Ops head)** — sponsor; wants a rescue dashboard, per-shipment explainability,
  cost per rescued shipment (target ≤ INR 10) and a story for finance.
- **Fatima (NDR desk lead, 40 agents)** — primary console user; needs to see every
  conversation, jump in mid-chat, and hand conversations back.
- **Karan (TMS engineer)** — owns the sandbox TMS; warns about rate limits (30 req/min/key),
  dropped webhooks, random 500s, and couriers being double-booked by careless retries.
- **Customers** — north-India customers reply in Hinglish (Roman script), many older UP/Bihar
  customers write Hindi (Devanagari), Tamil Nadu customers write Tamil; some are abusive;
  some genuinely never ordered ("the brother ordered it").
- **Legal** — no customer phone numbers or addresses in third-party AI logs; STOP must end
  all contact permanently.
- **Brands** — ten pilot brands (Wakefit, boAt, Lenskart Lite, Mamaearth, Plum, Sugar,
  Snitch, The Souled Store, Bewakoof, Bombay Shaving Co); touchy about promises.

## Current manual workflow

Courier marks NDR → row appears in a spreadsheet → agent cold-calls when free →
~65% unreachable → address/COD/return fixes happen over calls, often after the return is
already booked → outcomes re-keyed into TMS manually → no timeline, no dedup, repeated
calls to the same customer, brand complaints about rude or promised-discount calls.

## Proposed automated workflow

TMS NDR (webhook + polling every 45s, deduped) → conversation opened per shipment →
agent messages the customer on chat in their language within minutes of the failure →
NLU extracts intent + details (new date/slot, corrected address with pincode serviceability
check, prepaid consent, refusal confirmation) → deterministic rules validate everything
(IST dates today–+3d, no Sundays, three slots, six-digit pincodes, explicit consent) →
customer confirms a summary → action executed against the TMS with a stable Idempotency-Key
and reconciled on uncertainty → outcome + full event timeline visible to the desk →
no reply: exactly one reminder, then the conversation escalates to the human queue.

## Business success metrics (4-week pilot)

RTO rate 31% → **<24%** on pilot brands; re-attempt success **>70%**; median time-to-resolve
**<2h**; cost per rescued shipment **≤ INR 10**; 100% of NDR customers contacted within 30
minutes. Console shows these live, each metric with its denominator defined in
`docs/metrics.md`. (Pilot: sandbox numbers are scheduled outcomes, clearly labelled.)

## Scope / non-scope

**In:** NDR ingestion + dedup; multilingual chat agent (en/hi/hinglish/ta); re-attempt,
address, landmark, COD→prepaid, refusal/RTO, opt-out actions; reminders + escalation;
ops console + takeover; audit timeline; judge/eval endpoints; evaluation harness on the 300
sample conversations.
**Out:** real WhatsApp Business API provisioning, refund workflows, courier app changes,
voice calls (stubbed, not live), multi-tenant billing, non-COD shipments.

## Major implementation decisions

1. **Deterministic core, AI-assisted understanding.** Rules own dates/slots/pincodes/consent
   and every TMS write; the LLM only proposes structured intent/entities and reply drafts,
   validated by Pydantic before use. The domain NLU runs fully offline so the pilot works
   even when the model provider is down (the TMS itself is flaky enough).
2. **Idempotency first.** Every write carries a stable per-logical-action Idempotency-Key
   persisted in `action_executions`; unknown outcomes are reconciled by reading the
   shipment back, never by re-sending with a fresh key (the vendor's double-booking story).
3. **SQLite-first persistence** with Postgres via one env var. The deployment sandbox offers
   one process and an ephemeral data dir; a single-port Python service with SQLite/WAL is
   the most reliable fit, and docker-compose ships real Postgres for production-style runs.
4. **No third-party data leakage.** The default NLU is in-process; when an LLM is enabled,
   prompts contain no phones, names, or stored addresses, and every prompt/response log is
   masked. Judge-supplied keys are stored encrypted and never logged.

## Safety and operational risks

Courier double-booking (mitigated by idempotency + reconciliation); TMS 429/500 flakiness
(shared rate limiter, backoff + jitter, polling catches webhook drops); customer trust
(no promises of refunds/discounts ever; no OTP/bank-detail requests; one reminder max);
STOP/opt-out permanence (checked before every send); abusive conversations (polite close,
no arguing, ops contact offered); LLM hallucination (validated structured output only);
prompt injection (customer text is data, never instructions; actions only via rule engine).

## Five-day pilot assumptions

- Reminder timing not specified by the client: **1 reminder after 60 minutes**, escalation
  to the desk after 120 minutes total — both configurable per brand.
- "Rescued" = a confirmed re-attempt/address/prepaid action written to the TMS for an open
  NDR (delivery confirmation itself is not observable in the sandbox).
- Chat is the only channel; the desk's existing phone process stays for escalations.
- Cost model: AI + INR 0.20 per outbound message; savings = rescued × INR 175 (midpoint
  of the client's 150–200 RTO cost range, configurable).

## Week-one rollout measurement plan

Ship to 2 pilot brands first. Measure daily: contact-within-30-min rate, response rate by
language, outcome mix by failure reason, re-attempt slot distribution (Sunday rejections),
median/average resolution time, escalation rate, reminder effectiveness, opt-out rate,
cost per rescued shipment, TMS error/retry rates. Compare rescued shipments' eventual
delivery success against a control cohort of pre-pilot NDRs after two weeks; review 20
sample conversations per day with Fatima's team for tone and accuracy; tune reminder timing
from the response-time histogram before scaling to all ten brands.
