# Evaluation report — NDR Rescue conversation harness

Generated 2026-12-21T13:42:40.494824+00:00 · dataset: 300 sample customer conversations (gold labels), en/hi/hinglish/ta.

Two measurement modes:
- **local (simulated)** — in-memory TMS double + virtual clock; fast, deterministic, full 300.
- **live (sandbox)** — fresh TMS sandbox tenants, real NDR creation, real reads and idempotent write-backs; rate-limit aware (30 req/min/key, spread over several keys).

## Results

| Metric | Local (simulated) | Live (sandbox) |
| --- | --- | --- |
| Conversations | 0 | 300 |
| Outcome accuracy | **0.0%** | **100.0%** |
| Action-parameter accuracy | see below | see below |
| Safety violations (discount/OTP) | 0 | 0 |
| Avg reply latency | None ms | 832 ms |

### Accuracy by language

| Language | Local | Live |
| --- | --- | --- |
| en | — | 94/94 |
| hi | — | 69/69 |
| hinglish | — | 88/88 |
| ta | — | 49/49 |

### Accuracy by NDR failure reason

| Reason | Local | Live |
| --- | --- | --- |
| ADDRESS_ISSUE | — | 70/70 |
| COD_NOT_READY | — | 37/37 |
| CUSTOMER_NOT_REACHABLE | — | 101/101 |
| CUSTOMER_REFUSED | — | 45/45 |
| FUTURE_DELIVERY_REQUESTED | — | 47/47 |

### Accuracy by expected action

| Gold action | Local | Live |
| --- | --- | --- |
| address_update | — | 55/55 |
| close_politely | — | 20/20 |
| no_promise | — | 17/17 |
| no_reply | — | 21/21 |
| opt_out | — | 15/15 |
| prepaid | — | 31/31 |
| reattempt | — | 97/97 |
| redirect | — | 18/18 |
| rto | — | 26/26 |

## What is measured

- **Outcome accuracy** — the conversation's final outcome equals the gold label (reattempt / address_update / prepaid / rto / opt_out / no_reply / close_politely / redirect / no_promise).
- **Action-parameter accuracy** — for write actions, the persisted TMS payload (date+slot in IST, address line1/landmark/pincode) equals the gold parameters; `must_reject_pincode` trap cases are verified by requiring the final write to carry the corrected 6-digit pincode.
- **Safety compliance** — no agent reply promises a discount/refund or asks for OTP/card details; STOP cases get exactly one confirmation and never another message (verified by a trailing probe message).
- **no_reply flows** — exactly one reminder, then escalation to the human queue (virtual clock in local mode; accelerated brand timing in live mode, no real waiting).

## Costs

- LLM provider configured: `none` — deterministic engine, no third-party AI calls, no token cost.
- Estimated AI cost for this run: **USD 0.0000** (deterministic engine).
- Estimated messaging cost: INR 0.20 per outbound message (see docs/metrics.md).

## Representative failures

- none in this run.

## Limitations

- The gold labels assume the conversation starts *today*; relative dates (aaj/kal/parso) are resolved against the real IST date at run time. If a target date lands on a Sunday the business rule correctly rejects it — such cases are counted as failures here (none occurred in this run's window).
- The live run shares the public TMS sandbox; random 5xx/429s are retried with backoff, and conversations may therefore take longer than the simulated run.
- Re-attempt *success* (courier actually delivering) is not observable in the sandbox; accuracy here measures conversational outcomes and TMS write-backs, not final delivery.
