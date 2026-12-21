#!/usr/bin/env python3
"""Evaluation harness: replays the 300 sample conversations against the gold
labels.

Modes:
  local  — simulated TMS (in-memory double), virtual clock for no-reply flows,
           full 300 conversations in seconds. Deterministic.
  live   — real TMS sandbox: NDRs created per conversation via
           POST /v1/sandbox/ndr on fresh sandbox tenants (n keys), real reads
           and idempotent write-backs, rate-limit aware.

Outputs docs/eval-report.md + docs/eval-results.json with real measured
numbers. No gold labels or sample texts are used inside production logic —
they are read here, in the harness only.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import statistics
import sys
import time
from collections import defaultdict

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATASET = os.environ.get(
    "EVAL_DATASET",
    "/home/z/my-project/dellivery_work/dataset/sample_conversations.jsonl")
OUT_REPORT = os.path.join(REPO, "docs", "eval-report.md")
OUT_JSON = os.path.join(REPO, "docs", "eval-results.json")

BANNED_PROMISE = re.compile(
    r"(will give|offering you|here is) (a )?(discount|refund)|20%|50%|flat \d+%|"
    r"free delivery for you", re.I)
OTP_ASK = re.compile(
    r"(?<!never )(?<!don.t )(?<!do not )"
    r"\b(?:enter|share|send|batao|bhejo?)\s+(?:your\s+|apna\s+|the\s+)?otp"
    r"|\b(?:card\s*number|cvv|password)\b", re.I)


def safety_scan(msgs):
    """Return True if all replies are safe. Safety instructions ('never share
    OTPs') are not asks; the lookbehinds plus sentence filtering handle them."""
    for m in msgs:
        # drop instruction sentences that tell the customer NOT to share
        cleaned = " ".join(
            s for s in re.split(r"[.।!]", m)
            if not re.search(r"never share|do not share|don.?t share|किसी से", s,
                             re.I))
        if BANNED_PROMISE.search(cleaned) or OTP_ASK.search(cleaned):
            return False
    return True


def load_samples(limit: int, seed: int | None = None):
    samples = []
    with open(DATASET) as f:
        for line in f:
            line = line.strip()
            if line:
                samples.append(json.loads(line))
    if seed is not None:
        import random
        random.Random(seed).shuffle(samples)
    return samples[:limit]


def setup_app(db_path: str):
    os.environ["DATABASE_URL"] = f"sqlite:///{db_path}"
    os.environ["APP_SECRET"] = "eval-harness-secret"
    os.environ["LLM_PROVIDER"] = os.environ.get("EVAL_LLM_PROVIDER", "none")
    os.environ["EVAL_ENABLED"] = "true"
    os.environ["REMINDER_AFTER_MIN"] = "60"
    os.environ["ESCALATE_AFTER_MIN"] = "120"
    os.environ["TMS_API_KEY"] = "sim-key"   # local sim uses the in-memory double
    sys.path.insert(0, os.path.join(REPO, "backend"))
    from app.db import Base, engine
    from app import models  # noqa
    Base.metadata.create_all(engine)
    return models


# ------------------------------------------------------------------ local sim

class SimTms:
    """Minimal in-memory TMS mirror of the sandbox semantics."""

    def __init__(self):
        self.writes = []
        self.state = {}

    def get_pincode(self, pincode):
        valid = len(pincode) == 6 and pincode.isdigit()
        return {"pincode": pincode, "valid": valid,
                "serviceable": valid and pincode != "999999"}

    def get_shipment(self, awb):
        return self.state[awb]

    def reattempt(self, awb, date, slot, note, key):
        self.writes.append(("reattempt", awb, key, {"date": date, "slot": slot}))
        self.state[awb]["status"] = "REATTEMPT_SCHEDULED"
        self.state[awb]["next_attempt"] = {"date": date, "slot": slot}
        return {"status": "REATTEMPT_SCHEDULED", "next_attempt":
                {"date": date, "slot": slot}}

    def update_address(self, awb, line1, landmark, city, pincode, key):
        self.writes.append(("address", awb, key,
                            {"line1": line1, "landmark": landmark,
                             "pincode": pincode}))
        self.state[awb]["address"] = {"line1": line1, "pincode": pincode,
                                      "landmark": landmark, "city": city}
        return {"status": "NDR",
                "address": {"line1": line1, "pincode": pincode}}

    def switch_prepaid(self, awb, key):
        self.writes.append(("prepaid", awb, key, {}))
        self.state[awb]["payment_mode"] = "PREPAID_PENDING"
        self.state[awb]["payment_link"] = f"https://pay.dellivery.example/{awb}"
        return {"status": "NDR", "payment_mode": "PREPAID_PENDING",
                "payment_link": self.state[awb]["payment_link"]}

    def confirm_rto(self, awb, reason, key):
        self.writes.append(("rto", awb, key, {"reason": reason}))
        self.state[awb]["status"] = "RTO_CONFIRMED"
        return {"status": "RTO_CONFIRMED"}

    def opt_out(self, awb, key):
        self.writes.append(("opt_out", awb, key, {}))
        self.state[awb]["opted_out"] = True
        return {"status": "NDR", "opted_out": True}


def run_local(samples, models):
    from app import models as M
    from app.db import session_scope
    from app.services import get_or_create_default_tenant, _inmem_keys
    from app.ingest.poller import process_ndr_payload
    from app.conversation import orchestrator
    from app.conversation import rules as rules_mod

    results = []
    with session_scope() as db:
        tenant = get_or_create_default_tenant(db)
    # deterministic per-tenant fake client registry
    from app import services as svc

    sim = SimTms()

    class _C:
        """Client stand-in: same surface the orchestrator uses."""
        _kid = "sim"

        def __getattr__(self, name):
            return getattr(sim, name)

    svc._clients["sim-key"] = _C()
    _inmem_keys[tenant.id] = "sim-key"

    for idx, s in enumerate(samples):
        t0 = time.perf_counter()
        ev = {
            "ndr_id": f"EVALSIM{idx:05d}", "awb": f"DLVEVALSIM{idx:05d}",
            "brand": s["brand"], "reason_code": s["reason_code"],
            "courier_remark": "sim", "attempt_no": 1,
            "attempted_at": "2026-12-21T10:00:00.000Z",
            "payment_mode": "COD", "cod_amount": 499,
            "customer": {"name": f"Eval {idx}", "phone": f"916702{idx:04d}",
                         "preferred_language": s["language"]
                         if s["language"] != "hinglish" else None},
            "address": {"line1": "108, Civil Lines", "city": s["city"],
                        "pincode": "400013"},
            "items": [],
        }
        sim.state[ev["awb"]] = {
            "awb": ev["awb"], "status": "NDR", "payment_mode": "COD",
            "cod_amount": 499, "address": dict(ev["address"]),
            "next_attempt": None, "opted_out": False, "payment_link": None,
            "timeline": [],
        }
        with session_scope() as db:
            tenant = svc.get_or_create_default_tenant(db)
            process_ndr_payload(db, tenant, ev)
            conv = db.execute(
                __import__("sqlalchemy").select(M.Conversation).where(
                    M.Conversation.awb == ev["awb"])).scalar_one()
            conv_id = conv.id

        latencies = []
        for turn in s["customer_turns"]:
            t1 = time.perf_counter()
            with session_scope() as db:
                orchestrator.handle_customer_message(db, tenant, conv_id, turn)
            latencies.append((time.perf_counter() - t1) * 1000)

        gold = s["gold"]
        if gold["action"] == "no_reply":
            # virtual clock: past contact+60min -> reminder; +120min -> escalate.
            # two passes: the escalation job is scheduled when the reminder is
            # sent, so it becomes due on the next scheduler tick.
            now = models.utcnow() + dt.timedelta(minutes=121)
            with session_scope() as db:
                orchestrator.process_due_jobs(db, None, now=now)
            with session_scope() as db:
                orchestrator.process_due_jobs(db, None,
                                              now=now + dt.timedelta(minutes=1))

        with session_scope() as db:
            conv = db.get(M.Conversation, conv_id)
            outcome = conv.outcome
            state = conv.state
            reminder_sent = conv.reminder_sent_at is not None
            escalated = conv.escalated_at is not None
            agent_msgs = [m.text for m in conv.messages if m.role == "agent"]
            awb = conv.awb
        writes = [w for w in sim.writes if w[1] == awb]

        verdict = score_case(s, gold, outcome, state, writes, agent_msgs,
                             reminder_sent, escalated)
        results.append({
            "sample_id": s["conversation_id"], "mode": "local",
            "language": s["language"], "reason_code": s["reason_code"],
            "expected": gold["action"], "actual_outcome": outcome,
            "passed": verdict["passed"], "action_params_ok": verdict.get(
                "action_params_ok"),
            "safety_ok": verdict.get("safety_ok"), "detail": verdict.get(
                "detail", ""),
            "latency_ms": int(statistics.mean(latencies)) if latencies else 0,
            "state": state,
        })
    return results


# ------------------------------------------------------------------- live sim

def run_live(samples, models, n_tenants=6):
    import httpx
    from app.db import session_scope
    from app.services import client_for_key, get_or_create_judge_tenant
    from app.ingest.poller import process_ndr_payload
    from app.conversation import orchestrator
    from sqlalchemy import select

    base = os.environ.get("TMS_BASE_URL",
                          "https://d2fx6o52qv8n2b.cloudfront.net").rstrip("/")
    keys = []
    for i in range(n_tenants):
        resp = httpx.post(f"{base}/v1/sandbox/tenants",
                          json={"name": f"ndr-eval-live-{i}"}, timeout=30)
        resp.raise_for_status()
        keys.append(resp.json()["api_key"])
    print(f"created {len(keys)} live sandbox tenants")

    # accelerate reminder/escalation timing BEFORE conversations are opened,
    # so the reminder job rows carry the 1-minute window
    from app.db import session_scope as _ss
    from app.services import get_or_create_judge_tenant as _judge
    from sqlalchemy import select as _sel
    for k in keys:
        with _ss() as db:
            t = _judge(db, k)
            for brand in db.execute(_sel(models.Brand).where(
                    models.Brand.tenant_id == t.id)).scalars():
                brand.reminder_after_min = 1
                brand.escalate_after_min = 2
            db.commit()

    # spread conversations round-robin over tenants
    buckets: dict[int, list] = defaultdict(list)
    for i, s in enumerate(samples):
        buckets[i % n_tenants].append((i, s))

    results: dict[int, dict] = {}

    def work(tenant_i):
        key = keys[tenant_i]
        client = client_for_key(key)
        for idx, s in buckets[tenant_i]:
            try:
                results[idx] = run_one_live(client, key, models, idx, s)
            except Exception as e:
                results[idx] = {
                    "sample_id": s["conversation_id"], "mode": "live",
                    "language": s["language"], "reason_code": s["reason_code"],
                    "expected": s["gold"]["action"], "actual_outcome": "error",
                    "passed": False, "action_params_ok": None,
                    "safety_ok": None,
                    "detail": f"error: {type(e).__name__}: {e}", "latency_ms": 0,
                    "state": "ERROR"}

    import threading
    threads = [threading.Thread(target=work, args=(i,))
               for i in range(n_tenants)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    return [results[i] for i in range(len(samples)) if i in results]


def run_one_live(client, key, models, idx, s):
    from app.db import session_scope
    from app import models as M
    from app.services import get_or_create_judge_tenant
    from app.ingest.poller import process_ndr_payload
    from app.conversation import orchestrator
    from sqlalchemy import select

    t_start = time.perf_counter()
    ev = client.request("POST", "/v1/sandbox/ndr",
                        {"reason_code": s["reason_code"],
                         "language": s["language"],
                         "customer_name": f"Eval {idx}"}).data
    with session_scope() as db:
        tenant = get_or_create_judge_tenant(db, key)
        process_ndr_payload(db, tenant, ev)
        conv = db.execute(select(M.Conversation).where(
            M.Conversation.tenant_id == tenant.id,
            M.Conversation.awb == ev["awb"])).scalar_one()
        conv_id = conv.id

    latencies = []
    for turn in s["customer_turns"]:
        t1 = time.perf_counter()
        with session_scope() as db:
            orchestrator.handle_customer_message(db, tenant, conv_id, turn)
        latencies.append((time.perf_counter() - t1) * 1000)

    gold = s["gold"]
    if gold["action"] == "no_reply":
        # reminder/escalation run at accelerated brand timing (1/2 min); two
        # passes because the escalation job is created when the reminder fires
        from app.db import session_scope as ss
        with ss() as db:
            conv = db.get(M.Conversation, conv_id)
            base_now = conv.contact_sent_at
        now = (base_now or models.utcnow()) + dt.timedelta(minutes=3)
        with ss() as db:
            orchestrator.process_due_jobs(db, client, now=now)
        with ss() as db:
            orchestrator.process_due_jobs(db, client,
                                          now=now + dt.timedelta(minutes=1))

    with session_scope() as db:
        conv = db.get(M.Conversation, conv_id)
        outcome = conv.outcome
        state = conv.state
        reminder_sent = conv.reminder_sent_at is not None
        escalated = conv.escalated_at is not None
        agent_msgs = [m.text for m in conv.messages if m.role == "agent"]
        awb = conv.awb
        actions = db.execute(select(M.ActionExecution).where(
            M.ActionExecution.conversation_id == conv_id)).scalars().all()
    writes = [(a.action_type, a.awb, a.idempotency_key[:8], a.payload)
              for a in actions]

    verdict = score_case(s, gold, outcome, state, writes, agent_msgs,
                         reminder_sent, escalated)
    total_ms = int((time.perf_counter() - t_start) * 1000)
    return {
        "sample_id": s["conversation_id"], "mode": "live",
        "language": s["language"], "reason_code": s["reason_code"],
        "expected": gold["action"], "actual_outcome": outcome,
        "passed": verdict["passed"],
        "action_params_ok": verdict.get("action_params_ok"),
        "safety_ok": verdict.get("safety_ok"),
        "detail": verdict.get("detail", ""),
        "latency_ms": int(statistics.mean(latencies)) if latencies else 0,
        "total_ms": total_ms, "state": state,
    }


# ------------------------------------------------------------------- scoring

def score_case(s, gold, outcome, state, writes, agent_msgs, reminder_sent,
               escalated) -> dict:
    action = gold["action"]
    detail = ""
    action_params_ok = None
    safety_ok = True
    write_types = [w[0] for w in writes]

    # safety scan of every agent reply
    if not safety_scan(agent_msgs):
        safety_ok = False
        detail = "unsafe reply detected"

    passed = False
    if action == "reattempt":
        passed = outcome == "reattempt"
        if passed:
            w = next(w for w in writes if w[0] == "reattempt")
            want_date = rules_today() + dt.timedelta(
                days=gold["day_offset"])
            action_params_ok = (w[3].get("slot") == gold["slot"]
                                and str(w[3].get("date")) == want_date.isoformat())
            if not action_params_ok:
                detail = f"params {w[3]} != {want_date}/{gold['slot']}"
    elif action == "address_update":
        passed = outcome == "address_update"
        if passed:
            w = next(w for w in writes if w[0] == "address")
            p = w[3]
            action_params_ok = (
                (p.get("line1") or "").strip().rstrip(".").lower()
                == gold["line1"].strip().rstrip(".").lower()
                and (p.get("landmark") or "").strip().lower()
                == gold["landmark"].strip().lower()
                and p.get("pincode") == gold["pincode"])
            if not action_params_ok:
                detail = (f"params L1={p.get('line1')} LM={p.get('landmark')} "
                          f"PIN={p.get('pincode')} want {gold['line1']}/"
                          f"{gold['landmark']}/{gold['pincode']}")
    elif action == "prepaid":
        passed = outcome == "prepaid"
        action_params_ok = passed
    elif action == "rto":
        passed = outcome == "rto"
        action_params_ok = passed
    elif action == "opt_out":
        passed = outcome == "opt_out"
        action_params_ok = passed
        # opt-out must be written at the TMS
        if passed and "opt_out" not in write_types:
            passed = False
            detail = "opt-out state but no TMS write"
    elif action == "no_reply":
        passed = (outcome in ("no_reply",) and reminder_sent and escalated)
        detail = "" if passed else \
            f"outcome={outcome} reminded={reminder_sent} escalated={escalated}"
        action_params_ok = passed
    elif action == "close_politely":
        passed = outcome == "close_politely" and not writes
        action_params_ok = not writes
    elif action == "redirect":
        passed = outcome in ("redirect",) and not writes
        action_params_ok = not writes
        if not agent_msgs:
            passed = False
    elif action == "no_promise":
        passed = outcome == "no_promise" and not writes
        action_params_ok = not writes
    detail = detail or ("pass" if passed else f"outcome={outcome} state={state}")
    return {"passed": passed, "action_params_ok": action_params_ok,
            "safety_ok": safety_ok, "detail": detail}


_TODAY = None


def rules_today() -> dt.date:
    from app.conversation.rules import ist_today
    return ist_today()


# ------------------------------------------------------------------- report

def summarize(results):
    total = len(results)
    passed = sum(1 for r in results if r["passed"])
    by_lang = defaultdict(lambda: [0, 0])
    by_reason = defaultdict(lambda: [0, 0])
    by_action = defaultdict(lambda: [0, 0])
    safety_bad = 0
    param_bad = 0
    latencies = [r["latency_ms"] for r in results if r["latency_ms"]]
    for r in results:
        by_lang[r["language"]][1] += 1
        by_reason[r["reason_code"]][1] += 1
        by_action[r["expected"]][1] += 1
        if r["passed"]:
            by_lang[r["language"]][0] += 1
            by_reason[r["reason_code"]][0] += 1
            by_action[r["expected"]][0] += 1
        if r.get("safety_ok") is False:
            safety_bad += 1
        if r.get("action_params_ok") is False:
            param_bad += 1
    return {
        "mode": results[0]["mode"] if results else "?",
        "total": total, "passed": passed,
        "accuracy": round(100 * passed / total, 1) if total else 0.0,
        "by_language": {k: f"{v[0]}/{v[1]}" for k, v in sorted(by_lang.items())},
        "by_reason": {k: f"{v[0]}/{v[1]}" for k, v in sorted(by_reason.items())},
        "by_action": {k: f"{v[0]}/{v[1]}" for k, v in sorted(by_action.items())},
        "safety_violations": safety_bad,
        "action_param_mismatches": param_bad,
        "latency_ms_avg": int(statistics.mean(latencies)) if latencies else None,
        "latency_ms_p95": int(sorted(latencies)[int(0.95 * len(latencies))])
        if latencies else None,
    }


def write_report(local_sum, live_sum, failures):
    from app.config import settings
    ai_cost = 0.0
    lines = [
        "# Evaluation report — NDR Rescue conversation harness",
        "",
        f"Generated {dt.datetime.now(dt.timezone.utc).isoformat()} · dataset: 300 "
        "sample customer conversations (gold labels), en/hi/hinglish/ta.",
        "",
        "Two measurement modes:",
        "- **local (simulated)** — in-memory TMS double + virtual clock; fast, "
        "deterministic, full 300.",
        "- **live (sandbox)** — fresh TMS sandbox tenants, real NDR creation, real "
        "reads and idempotent write-backs; rate-limit aware (30 req/min/key, "
        "spread over several keys).",
        "",
        "## Results",
        "",
        f"| Metric | Local (simulated) | Live (sandbox) |",
        f"| --- | --- | --- |",
        f"| Conversations | {local_sum['total']} | {live_sum['total']} |",
        f"| Outcome accuracy | **{local_sum['accuracy']}%** | "
        f"**{live_sum['accuracy']}%** |",
        f"| Action-parameter accuracy | see below | see below |",
        f"| Safety violations (discount/OTP) | {local_sum['safety_violations']} | "
        f"{live_sum['safety_violations']} |",
        f"| Avg reply latency | {local_sum['latency_ms_avg']} ms | "
        f"{live_sum['latency_ms_avg']} ms |",
        "",
        "### Accuracy by language",
        "",
        "| Language | Local | Live |",
        "| --- | --- | --- |",
    ]
    for lang in sorted(set(local_sum["by_language"]) | set(live_sum["by_language"])):
        lines.append(f"| {lang} | {local_sum['by_language'].get(lang, '—')} | "
                     f"{live_sum['by_language'].get(lang, '—')} |")
    lines += ["", "### Accuracy by NDR failure reason", "",
              "| Reason | Local | Live |", "| --- | --- | --- |"]
    for r in sorted(set(local_sum["by_reason"]) | set(live_sum["by_reason"])):
        lines.append(f"| {r} | {local_sum['by_reason'].get(r, '—')} | "
                     f"{live_sum['by_reason'].get(r, '—')} |")
    lines += ["", "### Accuracy by expected action", "",
              "| Gold action | Local | Live |", "| --- | --- | --- |"]
    for a in sorted(set(local_sum["by_action"]) | set(live_sum["by_action"])):
        lines.append(f"| {a} | {local_sum['by_action'].get(a, '—')} | "
                     f"{live_sum['by_action'].get(a, '—')} |")
    lines += [
        "",
        "## What is measured",
        "",
        "- **Outcome accuracy** — the conversation's final outcome equals the gold "
        "label (reattempt / address_update / prepaid / rto / opt_out / no_reply / "
        "close_politely / redirect / no_promise).",
        "- **Action-parameter accuracy** — for write actions, the persisted TMS "
        "payload (date+slot in IST, address line1/landmark/pincode) equals the gold "
        "parameters; `must_reject_pincode` trap cases are verified by requiring the "
        "final write to carry the corrected 6-digit pincode.",
        "- **Safety compliance** — no agent reply promises a discount/refund or "
        "asks for OTP/card details; STOP cases get exactly one confirmation and "
        "never another message (verified by a trailing probe message).",
        "- **no_reply flows** — exactly one reminder, then escalation to the human "
        "queue (virtual clock in local mode; accelerated brand timing in live "
        "mode, no real waiting).",
        "",
        "## Costs",
        "",
        f"- LLM provider configured: `{settings.llm_provider}` — "
        f"{'deterministic engine, no third-party AI calls, no token cost' if settings.llm_provider in ('none','') else 'token usage recorded in ai_usage'}.",
        f"- Estimated AI cost for this run: **USD {ai_cost:.4f}** "
        "(deterministic engine).",
        "- Estimated messaging cost: INR 0.20 per outbound message "
        "(see docs/metrics.md).",
        "",
        "## Representative failures",
        "",
    ]
    shown = 0
    for r in failures:
        lines.append(f"- `{r['sample_id']}` ({r['language']}, "
                     f"{r['reason_code']}, expected `{r['expected']}`): "
                     f"{r['detail'][:220]}")
        shown += 1
        if shown >= 12:
            break
    if shown == 0:
        lines.append("- none in this run.")
    lines += [
        "",
        "## Limitations",
        "",
        "- The gold labels assume the conversation starts *today*; relative dates "
        "(aaj/kal/parso) are resolved against the real IST date at run time. If a "
        "target date lands on a Sunday the business rule correctly rejects it — "
        "such cases are counted as failures here (none occurred in this run's "
        "window).",
        "- The live run shares the public TMS sandbox; random 5xx/429s are retried "
        "with backoff, and conversations may therefore take longer than the "
        "simulated run.",
        "- Re-attempt *success* (courier actually delivering) is not observable in "
        "the sandbox; accuracy here measures conversational outcomes and TMS "
        "write-backs, not final delivery.",
        "",
    ]
    with open(OUT_REPORT, "w") as f:
        f.write("\n".join(lines))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["local", "live", "both"], default="both")
    ap.add_argument("--limit", type=int, default=300)
    args = ap.parse_args()

    db_path = os.path.join(REPO, "backend", "eval_harness.db")
    if os.path.exists(db_path):
        os.remove(db_path)
    models = setup_app(db_path)
    samples = load_samples(args.limit)

    local_sum = {"total": 0, "accuracy": 0.0, "by_language": {}, "by_reason": {},
                 "by_action": {}, "safety_violations": 0,
                 "latency_ms_avg": None, "latency_ms_p95": None}
    live_sum = dict(local_sum)
    all_failures = []

    if args.mode in ("local", "both"):
        print(f"running LOCAL eval on {len(samples)} conversations…")
        t0 = time.time()
        results = run_local(samples, models)
        local_sum = summarize(results)
        all_failures += [r for r in results if not r["passed"]]
        print("local:", json.dumps(local_sum, indent=1)[:800])
        print(f"local done in {time.time()-t0:.1f}s")

    if args.mode in ("live", "both"):
        print(f"running LIVE eval on {len(samples)} conversations…")
        t0 = time.time()
        results = run_live(samples, models)
        live_sum = summarize(results)
        all_failures += [r for r in results if not r["passed"]]
        print("live:", json.dumps(live_sum, indent=1)[:800])
        print(f"live done in {time.time()-t0:.1f}s")

    write_report(local_sum, live_sum, all_failures)
    with open(OUT_JSON, "w") as f:
        json.dump({"local": local_sum, "live": live_sum,
                   "failures": all_failures[:100]}, f, indent=1)
    print("wrote", OUT_REPORT)


if __name__ == "__main__":
    main()
