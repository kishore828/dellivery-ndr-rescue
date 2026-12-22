# Dellivery NDR Rescue — Discovery document

**Client:** Ritu Malhotra, Head of Last-Mile Ops, Dellivery · **Pilot:** 5 days · **Prepared by:** FDE · **21 Dec 2026**

## Business problem
~18% of Dellivery's COD shipments fail first attempt. A 40-person Gurugram desk calls from spreadsheets, reaching ~35% of customers after couriers mark shipments for return. 31% of pilot-brand orders end in RTO (INR 150–200 two-way freight loss each), causing brand churn due to missing shipment visibility and slow address/payment resolution.

## Stakeholders and users
- **Ritu (Ops head):** Rescue KPI dashboard, per-shipment explainability, cost/rescued ≤ INR 10, finance ROI.
- **Fatima (Desk lead, 40 agents):** Live inbox, timeline visibility, seamless human takeover and release.
- **Karan (TMS engineer):** Owns sandbox TMS (50/page NDR feed, 30 req/min/key limit, dropped webhooks, random 500s, `Idempotency-Key` dedup, pincode check API, `/opt-out` API).
- **Customers:** Multilingual replies — English, Hindi (Devanagari), Hinglish, Tamil; occasional abuse (polite close) or "never ordered / brother ordered" refusals (mark RTO without arguing).
- **Legal & Brands (10 pilot brands):** Mask PII before external AI calls; STOP calls TMS `/opt-out` and halts contact; never offer discounts/refunds (Wakefit, boAt, Lenskart Lite, Mamaearth, Plum, Sugar, Snitch, Souled Store, Bewakoof, Bombay Shaving Co).

## Workflow: manual vs. automated
- **Current manual:** Courier NDR -> spreadsheet -> late cold call (~65% unreachable) -> manual TMS re-entry after RTO booking -> repeated calls and unlogged discount promises.
- **Proposed automated:** Webhook + 45s paginated TMS poller (50/page, deduped on `ndr_id`) -> instant multilingual chat outreach -> hybrid NLU (deterministic + PII-masked Groq/Gemini refinement) -> deterministic rules validate IST dates (today..+3d, no Sundays), slots (`morning`/`afternoon`/`evening`), address (house/flat no., landmark & live 6-digit pincode serviceability check), TMS payment-link switch & explicit consent -> idempotent TMS writes (`Idempotency-Key` + read-back reconciliation) -> max 1 reminder, then human escalation.

## Business success metrics (4-week pilot)
Cut RTO 31% -> **<24%**; re-attempt success **>70%**; median resolution **<2h**; cost/rescued **≤ INR 10**; <30m first contact. All dashboard denominators follow `docs/metrics.md`; sandbox metrics label scheduled outcomes (`rescued != final delivery`).

## Scope / non-scope
- **In:** NDR ingestion & dedup; en/hi/hinglish/ta chat agent; re-attempt, address/landmark, COD->prepaid, RTO & STOP actions; DB-backed reminders/escalation; ops console & takeover; judge APIs; 520-conversation eval harness.
- **Out:** Real WhatsApp Business API provisioning, refund settlement, courier mobile app changes, live outbound voice calls, multi-tenant billing, prepaid-first shipments.

## Major architecture decisions
1. **Deterministic safety core + hybrid NLU:** Rules own dates, slots, pincodes, consent, STOP (checked before human takeover), and TMS writes. Configured LLMs only parse masked text into Pydantic schemas; uncertain inputs trigger clarification.
2. **Idempotent writes & reconciliation:** Deterministic SHA-256 `Idempotency-Key` per logical payload in `action_executions`; transport timeouts/5xx trigger `GET /v1/shipments/{awb}` read-back reconciliation before retry.
3. **PostgreSQL production persistence + SQLite dev parity:** `normalize_database_url()` maps `postgres://`/`postgresql://` to `postgresql+psycopg://` for Alembic and SQLAlchemy; DB-backed reminders, opt-outs (`OptOut`), and `action_executions` survive restarts.
4. **PII boundary:** `mask_for_ai_with_check()` redacts names, phones, emails, payments, flat/street/landmark/city tokens and skips external LLM calls when unmasked personal info is suspected. Encrypted judge keys are never logged.

## Safety and operational risks
- Courier duplicate bookings (idempotency keys + unique claim row + read reconciliation); TMS 429/500 flakiness (cross-worker `flock` rate limiter, backoff+jitter, polling catch-up); customer trust (zero refund/discount/OTP requests); prompt injection treated strictly as untrusted customer text.

## Pilot assumptions & Week-1 rollout plan
- **Assumptions:** 1 reminder at 60 min, desk escalation at 120 min (brand-configurable); INR 0.20/outbound message + AI cost; savings = `rescued × INR 175`.
- **Week-1 rollout:** Launch on 2 pilot brands; track 30m contact rate, language/reason accuracy, Sunday rejections, median resolution, escalation rate, idempotency hits, and 2-week control-cohort delivery lift while sampling 20 chats/day with Fatima's desk before scaling to all 10 brands.
