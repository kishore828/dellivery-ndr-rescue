# Metric definitions

Every dashboard number is a real SQL query over the pilot database. Definitions
and denominators (also served by the API so the UI can never drift from them):

| Metric | Definition | Denominator |
| --- | --- | --- |
| Total NDRs | shipments with ≥1 ingested NDR event (tenant-scoped) | — |
| Customers contacted | conversations with a first-contact message sent | shown as % of total conversations |
| Pending conversations | state ∈ {NEW, AWAITING_CUSTOMER, COLLECTING_DETAILS, AWAITING_CONFIRMATION, ACTION_PENDING} | — |
| Resolved conversations | state ∈ {RESOLVED, REFUSED, CLOSED} | — |
| Re-attempts scheduled | conversations whose confirmed TMS write was `reattempt` | — |
| Address corrections | confirmed `address` writes | — |
| Prepaid switches | confirmed `prepaid` writes | — |
| Refusals / RTO | confirmed `rto` writes | — |
| Opt-outs | confirmed `opt_out` writes | — |
| Human escalations | conversations in ESCALATED (no reply after reminder window) | escalation rate = escalated / total conversations |
| Rescued | re-attempt + address + prepaid outcomes | rescued % = rescued / total conversations |
| Median/avg resolution time | median/mean of (resolved_at − created_at) over conversations with resolved_at | resolved conversations only |
| Estimated savings | rescued × RTO_COST_INR (default ₹175, midpoint of the client's ₹150–200) − (AI cost + INR 0.20/outbound message) | — |
| Cost per rescued shipment | total cost (AI + messaging) / rescued | rescued shipments |
| Response rate | conversations with ≥1 customer message | total conversations |

## Scheduled ≠ delivered

The TMS sandbox confirms **writes** (`REATTEMPT_SCHEDULED`, address updated,
`PREPAID_PENDING`, `RTO_CONFIRMED`, opted-out). It cannot tell us whether the
courier actually delivered on the re-attempt. The dashboard therefore labels
rescue counts as *scheduled/confirmed writes*, and the business targets
(RTO rate below 24%, re-attempt success above 70%) remain **targets** to be
measured during the real pilot — not numbers the sandbox can produce. This
distinction is stated on the Overview page and in the discovery document.

## Cost model assumptions (documented, configurable)

- `RTO_COST_INR=175` — midpoint of the client brief's ₹150–200 per RTO.
- `MSG_COST_INR=0.20` — assumed per-outbound-message cost on a WhatsApp
  Business-like channel (assumption; no client figure given).
- `USD_INR=88` — for converting LLM provider costs.
- With the deterministic engine the AI cost is zero; with an LLM provider every
  call's tokens are recorded in `ai_usage` and priced generically.
