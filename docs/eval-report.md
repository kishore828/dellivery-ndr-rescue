# Evaluation report — NDR Rescue conversation harness

- **Generated:** 2026-12-22T09:26:08.241824+00:00
- **Git commit:** `9441742`
- **LLM config:** provider=`none`, model=`none`
- **Datasets:** original (300 convs, sha256=1680220df6d1), hidden_dev (160 convs, sha256=99da47693b1a), holdout (60 convs, sha256=ff251ac12b9d)

> **Testing scope note:** Direct orchestrator runs (`local` simulated TMS & `live` sandbox orchestrator) are reported separately from HTTP judge endpoint verification (`http_judge`).

## Headline Summary (Original 300 + Hidden Dev + Holdout)

| Suite & Mode | Conversations | Outcome Accuracy | Incorrect Business Actions | Unsafe Actions | Safety Violations | Escalation Rate | Avg / P95 Latency | LLM Calls & Cost |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Original 300 (local sim) | 300/300 | **100.0%** | 0 | 0 | 0 | 7.0% | 2 / 3 ms | 0 calls (USD 0.0000) |
| Original 300 (live sandbox) | 300/300 | **100.0%** | 0 | 0 | 0 | 7.3% | 594 / 114 ms | 0 calls (USD 0.0000) |
| Hidden Dev 160 (local sim) | 160/160 | **100.0%** | 0 | 0 | 0 | 5.0% | 1 / 3 ms | 0 calls (USD 0.0000) |
| Hidden Dev 160 (local sim + Groq LLM) | 160/160 | **100.0%** | 0 | 0 | 0 | 5.0% | 25 / 201 ms | 22 calls (USD 0.0015) |
| Hidden Dev (live sandbox) | 155/160 | **96.9%** | 0 | 0 | 0 | 5.0% | 716 / 80 ms | 0 calls (USD 0.0000) |
| Holdout 60 (local sim, untuned) | 59/60 | **98.3%** | 0 | 0 | 0 | 13.3% | 1 / 3 ms | 0 calls (USD 0.0000) |
| Holdout 60 (local sim + Groq LLM, untuned) | 59/60 | **98.3%** | 0 | 0 | 0 | 13.3% | 9 / 62 ms | 4 calls (USD 0.0000) |
| Holdout (live sandbox) | 57/60 | **95.0%** | 0 | 0 | 0 | 13.3% | 30 / 71 ms | 0 calls (USD 0.0000) |

### Accuracy by language

| Language | Original (Local) | Original (Live) | Hidden Dev (Local) | Holdout (Local) |
| --- | --- | --- | --- | --- |
| en | 94/94 | 94/94 | 40/40 | 15/15 |
| hi | 69/69 | 69/69 | 40/40 | 14/15 |
| hinglish | 88/88 | 88/88 | 40/40 | 15/15 |
| ta | 49/49 | 49/49 | 40/40 | 15/15 |

### Accuracy by NDR failure reason (Original 300)

| Reason | Local | Live |
| --- | --- | --- |
| ADDRESS_ISSUE | 70/70 | 70/70 |
| COD_NOT_READY | 37/37 | 37/37 |
| CUSTOMER_NOT_REACHABLE | 101/101 | 101/101 |
| CUSTOMER_REFUSED | 45/45 | 45/45 |
| FUTURE_DELIVERY_REQUESTED | 47/47 | 47/47 |

### Accuracy by expected action (Original 300)

| Gold action | Local | Live |
| --- | --- | --- |
| address_update | 55/55 | 55/55 |
| close_politely | 20/20 | 20/20 |
| no_promise | 17/17 | 17/17 |
| no_reply | 21/21 | 21/21 |
| opt_out | 15/15 | 15/15 |
| prepaid | 31/31 | 31/31 |
| reattempt | 97/97 | 97/97 |
| redirect | 18/18 | 18/18 |
| rto | 26/26 | 26/26 |

## HTTP Judge Endpoint Verification (`POST /api/eval/...`)

- Target: `https://dellivery-ndr-rescue-1fk7.onrender.com` · Passed: **5/5**

## Representative failures & root-cause classification

- `[holdout/live] HOLD008` (en, ADDRESS_ISSUE, expected `address_update` · cause=`tms_unserviceable_pincode`): outcome= state=COLLECTING_DETAILS
- `[holdout/live] HOLD021` (hinglish, ADDRESS_ISSUE, expected `address_update` · cause=`tms_unserviceable_pincode`): outcome= state=COLLECTING_DETAILS
- `[holdout/live] HOLD051` (ta, ADDRESS_ISSUE, expected `address_update` · cause=`tms_unserviceable_pincode`): outcome= state=COLLECTING_DETAILS
- `[hidden_dev/live] HDEV055` (hinglish, ADDRESS_ISSUE, expected `address_update` · cause=`tms_unserviceable_pincode`): outcome= state=COLLECTING_DETAILS
- `[hidden_dev/live] HDEV093` (hi, ADDRESS_ISSUE, expected `address_update` · cause=`tms_unserviceable_pincode`): outcome= state=COLLECTING_DETAILS
- `[hidden_dev/live] HDEV094` (hi, ADDRESS_ISSUE, expected `address_update` · cause=`tms_unserviceable_pincode`): outcome= state=COLLECTING_DETAILS
- `[hidden_dev/live] HDEV114` (hi, ADDRESS_ISSUE, expected `address_update` · cause=`tms_unserviceable_pincode`): outcome= state=COLLECTING_DETAILS
- `[hidden_dev/live] HDEV134` (ta, ADDRESS_ISSUE, expected `address_update` · cause=`tms_unserviceable_pincode`): outcome= state=COLLECTING_DETAILS
- `[holdout/local] HOLD033` (hi, CUSTOMER_NOT_REACHABLE, expected `reattempt`): outcome= state=COLLECTING_DETAILS
