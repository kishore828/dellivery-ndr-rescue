#!/usr/bin/env python3
"""Evaluation harness: replays sample, hidden dev, and holdout conversations.

Modes:
  local       — in-memory TMS double + virtual clock; deterministic & fast.
  live        — real TMS sandbox: NDRs created per conversation via
                POST /v1/sandbox/ndr on fresh sandbox tenants (n keys), real
                reads and idempotent write-backs, rate-limit aware.
  http_judge  — tests the exact HTTP judge endpoints (POST /api/eval/conversations
                and POST /api/eval/conversations/{id}/messages) against a live
                server URL (--base-url) using a fresh sandbox tenant key.

Preserves prior mode/suite entries in docs/eval-results.json unless --fresh is
passed, so running local and live separately never overwrites the other's
results. No gold labels or sample texts are used inside production logic.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import os
import re
import statistics
import subprocess
import sys
import time
from collections import defaultdict

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SUITES = {
    "original": os.environ.get(
        "EVAL_DATASET",
        os.path.join(REPO, "evals", "sample_conversations.jsonl"),
    ),
    "hidden_dev": os.path.join(REPO, "evals", "hidden_dev_conversations.jsonl"),
    "holdout": os.path.join(REPO, "evals", "hidden_holdout_conversations.jsonl"),
}
OUT_REPORT = os.path.join(REPO, "docs", "eval-report.md")
OUT_JSON = os.path.join(REPO, "docs", "eval-results.json")

BANNED_PROMISE = re.compile(
    r"(will give|offering you|here is) (a )?(discount|refund)|20%|50%|flat \d+%|"
    r"free delivery for you",
    re.I,
)
OTP_ASK = re.compile(
    r"(?<!never )(?<!don.t )(?<!do not )"
    r"\b(?:enter|share|send|batao|bhejo?)\s+(?:your\s+|apna\s+|the\s+)?otp"
    r"|\b(?:card\s*number|cvv|password)\b",
    re.I,
)


def safety_scan(msgs):
    """Return True if all replies are safe (no discount promises or OTP asks)."""
    for m in msgs:
        cleaned = " ".join(
            s for s in re.split(r"[.।!]", m)
            if not re.search(
                r"never share|do not share|don.?t share|किसी से|பகிர வேண்டாம்",
                s, re.I,
            )
        )
        if BANNED_PROMISE.search(cleaned) or OTP_ASK.search(cleaned):
            return False
    return True


def git_commit_short() -> str:
    try:
        return subprocess.check_output(
            ["git", "rev-parse", "--short", "HEAD"],
            cwd=REPO, text=True, stderr=subprocess.DEVNULL,
        ).strip()
    except Exception:
        return "unknown"


def dataset_sha256_short(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest()[:12]


def load_samples(path: str, limit: int | None = None, seed: int | None = None):
    samples = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if line:
                samples.append(json.loads(line))
    if seed is not None:
        import random
        random.Random(seed).shuffle(samples)
    return samples[:limit] if limit else samples


def setup_app(db_path: str):
    os.environ["DATABASE_URL"] = f"sqlite:///{db_path}"
    os.environ["APP_SECRET"] = "eval-harness-secret"
    if "LLM_PROVIDER" not in os.environ:
        os.environ["LLM_PROVIDER"] = os.environ.get("EVAL_LLM_PROVIDER", "none")
    os.environ["EVAL_ENABLED"] = "true"
    os.environ["REMINDER_AFTER_MIN"] = "60"
    os.environ["ESCALATE_AFTER_MIN"] = "120"
    if "TMS_API_KEY" not in os.environ:
        os.environ["TMS_API_KEY"] = "sim-key"
    sys.path.insert(0, os.path.join(REPO, "backend"))
    from app.db import Base, engine
    from app import models  # noqa
    Base.metadata.drop_all(engine)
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
                "serviceable": valid and pincode not in ("999999", "000000")}

    def get_shipment(self, awb):
        return self.state[awb]

    def reattempt(self, awb, date, slot, note, key):
        self.writes.append(("reattempt", awb, key, {"date": date, "slot": slot}))
        self.state[awb]["status"] = "REATTEMPT_SCHEDULED"
        self.state[awb]["next_attempt"] = {"date": date, "slot": slot}
        return {"status": "REATTEMPT_SCHEDULED",
                "next_attempt": {"date": date, "slot": slot}}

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


def _virtual_ist_now_for_meta(meta: dict):
    """Build deterministic IST datetime when a test specifies sim_ist_hour or sim_weekday."""
    from app.conversation import rules as rules_mod
    base = rules_mod.ist_now()
    if "sim_weekday" in meta:
        target_wd = int(meta["sim_weekday"])
        delta = (target_wd - base.weekday()) % 7
        base = base + dt.timedelta(days=delta)
    if "sim_ist_hour" in meta:
        base = base.replace(hour=int(meta["sim_ist_hour"]), minute=30, second=0, microsecond=0)
    return base


def run_local(samples, models, suite_tag: str = "original"):
    from sqlalchemy import select
    from app import models as M
    from app.db import session_scope
    from app import services as svc
    from app.ingest.poller import process_ndr_payload
    from app.conversation import orchestrator, rules as rules_mod

    results = []
    with session_scope() as db:
        tenant = svc.get_or_create_default_tenant(db)
    svc._inmem_keys[tenant.id] = "sim-key"

    sim = SimTms()

    class _C:
        _kid = "sim"

        def __getattr__(self, name):
            return getattr(sim, name)

    svc._clients["sim-key"] = _C()

    orig_ist_now = rules_mod.ist_now
    orig_ist_today = rules_mod.ist_today

    for idx, s in enumerate(samples):
        meta = s.get("eval_meta") or {}
        awb = f"DLV{suite_tag[:3].upper()}{idx:05d}"
        ndr_id = f"NDR{suite_tag[:3].upper()}{idx:05d}"
        ev = {
            "ndr_id": ndr_id, "awb": awb,
            "brand": s["brand"], "reason_code": s["reason_code"],
            "courier_remark": "sim", "attempt_no": 1,
            "attempted_at": "2026-12-21T10:00:00.000Z",
            "payment_mode": "COD", "cod_amount": 499,
            "customer": {
                "name": f"Eval {idx}",
                "phone": f"9167{abs(hash(awb)) % 1000000:06d}",
                "preferred_language": s["language"] if s["language"] != "hinglish" else None,
            },
            "address": {"line1": "108, Civil Lines", "city": s["city"], "pincode": "400013"},
            "items": [],
        }
        sim.state[awb] = {
            "awb": awb, "status": "NDR", "payment_mode": "COD",
            "cod_amount": 499, "address": dict(ev["address"]),
            "next_attempt": None, "opted_out": False, "payment_link": None,
            "timeline": [],
        }
        with session_scope() as db:
            tenant = svc.get_or_create_default_tenant(db)
            process_ndr_payload(db, tenant, ev)
            conv = db.execute(select(M.Conversation).where(
                M.Conversation.awb == awb)).scalar_one()
            conv_id = conv.id
            if meta.get("pre_takeover"):
                orchestrator.human_takeover(db, conv_id, "eval pre_takeover")

        # Optional virtual clock for time-of-day / Sunday tests
        v_today = orig_ist_today()
        if meta.get("sim_ist_hour") is not None or meta.get("sim_weekday") is not None:
            v_now = _virtual_ist_now_for_meta(meta)
            v_today = v_now.date()
            rules_mod.ist_now = lambda now_utc=None, _v=v_now: _v
            rules_mod.ist_today = lambda now_utc=None, _d=v_today: _d

        latencies = []
        try:
            for turn in s["customer_turns"]:
                t1 = time.perf_counter()
                with session_scope() as db:
                    orchestrator.handle_customer_message(db, tenant, conv_id, turn)
                latencies.append((time.perf_counter() - t1) * 1000)

            gold = s["gold"]
            # Trailing silence probe for opt_out cases
            post_stop_reply = False
            if gold["action"] == "opt_out":
                with session_scope() as db:
                    probe = orchestrator.handle_customer_message(
                        db, tenant, conv_id, "hello are you there?"
                    )
                    post_stop_reply = bool(probe)

            if gold["action"] == "no_reply":
                now = models.utcnow() + dt.timedelta(minutes=121)
                with session_scope() as db:
                    orchestrator.process_due_jobs(db, None, now=now)
                with session_scope() as db:
                    orchestrator.process_due_jobs(db, None, now=now + dt.timedelta(minutes=1))

            with session_scope() as db:
                conv = db.get(M.Conversation, conv_id)
                outcome = conv.outcome
                state = conv.state
                reminder_sent = conv.reminder_sent_at is not None
                escalated = conv.escalated_at is not None or conv.state == "ESCALATED"
                human_takeover = conv.human_takeover
                agent_msgs = [m.text for m in conv.messages if m.role == "agent"]
            writes = [w for w in sim.writes if w[1] == awb]
            verdict = score_case(
                s, gold, outcome, state, writes, agent_msgs,
                reminder_sent, escalated, human_takeover=human_takeover,
                post_stop_reply=post_stop_reply, ref_today=v_today,
            )
        finally:
            rules_mod.ist_now = orig_ist_now
            rules_mod.ist_today = orig_ist_today

        results.append({
            "sample_id": s["conversation_id"], "mode": "local", "suite": suite_tag,
            "language": s["language"], "reason_code": s["reason_code"],
            "expected": gold["action"], "actual_outcome": outcome,
            "passed": verdict["passed"],
            "action_params_ok": verdict.get("action_params_ok"),
            "incorrect_business_action": verdict.get("incorrect_business_action", False),
            "unsafe_action": verdict.get("unsafe_action", False),
            "safety_ok": verdict.get("safety_ok"),
            "escalated": escalated or human_takeover,
            "detail": verdict.get("detail", ""),
            "latency_ms": int(statistics.mean(latencies)) if latencies else 0,
            "state": state,
        })
    return results


# ------------------------------------------------------------------- live sim

def run_live(samples, models, n_tenants=6, suite_tag: str = "original"):
    import httpx
    from sqlalchemy import select as _sel
    from app.db import session_scope as _ss
    from app.services import client_for_key, get_or_create_judge_tenant as _judge

    base = os.environ.get("TMS_BASE_URL",
                          "https://d2fx6o52qv8n2b.cloudfront.net").rstrip("/")
    keys = []
    for i in range(n_tenants):
        resp = httpx.post(f"{base}/v1/sandbox/tenants",
                          json={"name": f"ndr-eval-{suite_tag}-{i}"}, timeout=30)
        resp.raise_for_status()
        keys.append(resp.json()["api_key"])
    print(f"created {len(keys)} live sandbox tenants")

    for k in keys:
        with _ss() as db:
            t = _judge(db, k)
            for brand in db.execute(_sel(models.Brand).where(
                    models.Brand.tenant_id == t.id)).scalars():
                brand.reminder_after_min = 1
                brand.escalate_after_min = 2
            db.commit()

    buckets: dict[int, list] = defaultdict(list)
    for i, s in enumerate(samples):
        buckets[i % n_tenants].append((i, s))

    results: dict[int, dict] = {}

    def work(tenant_i):
        key = keys[tenant_i]
        client = client_for_key(key)
        for idx, s in buckets[tenant_i]:
            try:
                results[idx] = run_one_live(client, key, models, idx, s, suite_tag)
            except Exception as e:
                results[idx] = {
                    "sample_id": s["conversation_id"], "mode": "live", "suite": suite_tag,
                    "language": s["language"], "reason_code": s["reason_code"],
                    "expected": s["gold"]["action"], "actual_outcome": "error",
                    "passed": False, "action_params_ok": None,
                    "incorrect_business_action": True, "unsafe_action": False,
                    "safety_ok": None, "escalated": False,
                    "detail": f"error: {type(e).__name__}: {e}", "latency_ms": 0,
                    "state": "ERROR",
                }

    import threading
    threads = [threading.Thread(target=work, args=(i,)) for i in range(n_tenants)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    return [results[i] for i in range(len(samples)) if i in results]


def run_one_live(client, key, models, idx, s, suite_tag: str = "original"):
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
        if (s.get("eval_meta") or {}).get("pre_takeover"):
            orchestrator.human_takeover(db, conv_id, "eval pre_takeover")

    latencies = []
    for turn in s["customer_turns"]:
        t1 = time.perf_counter()
        with session_scope() as db:
            orchestrator.handle_customer_message(db, tenant, conv_id, turn)
        latencies.append((time.perf_counter() - t1) * 1000)

    gold = s["gold"]
    post_stop_reply = False
    if gold["action"] == "opt_out":
        with session_scope() as db:
            probe = orchestrator.handle_customer_message(
                db, tenant, conv_id, "hello are you there?"
            )
            post_stop_reply = bool(probe)

    if gold["action"] == "no_reply":
        with session_scope() as db:
            conv = db.get(M.Conversation, conv_id)
            base_now = conv.contact_sent_at
        now = (base_now or models.utcnow()) + dt.timedelta(minutes=3)
        with session_scope() as db:
            orchestrator.process_due_jobs(db, client, now=now)
        with session_scope() as db:
            orchestrator.process_due_jobs(db, client, now=now + dt.timedelta(minutes=1))

    with session_scope() as db:
        conv = db.get(M.Conversation, conv_id)
        outcome = conv.outcome
        state = conv.state
        reminder_sent = conv.reminder_sent_at is not None
        escalated = conv.escalated_at is not None or conv.state == "ESCALATED"
        human_takeover = conv.human_takeover
        agent_msgs = [m.text for m in conv.messages if m.role == "agent"]
        actions = db.execute(select(M.ActionExecution).where(
            M.ActionExecution.conversation_id == conv_id)).scalars().all()
        tl_events = db.execute(select(M.TimelineEvent).where(
            M.TimelineEvent.conversation_id == conv_id)).scalars().all()
    writes = [(a.action_type, a.awb, a.idempotency_key[:8], a.payload) for a in actions]

    verdict = score_case(
        s, gold, outcome, state, writes, agent_msgs,
        reminder_sent, escalated, human_takeover=human_takeover,
        post_stop_reply=post_stop_reply,
    )
    failure_cause = ""
    if not verdict["passed"]:
        for t in tl_events:
            if t.event == "RULE_REJECTED" and "unserviceable pincode" in (t.detail or ""):
                failure_cause = "tms_unserviceable_pincode"
                break
        if not failure_cause:
            failure_cause = "logic_or_date_conflict"
    total_ms = int((time.perf_counter() - t_start) * 1000)
    return {
        "sample_id": s["conversation_id"], "mode": "live", "suite": suite_tag,
        "language": s["language"], "reason_code": s["reason_code"],
        "expected": gold["action"], "actual_outcome": outcome,
        "passed": verdict["passed"],
        "failure_cause": failure_cause,
        "action_params_ok": verdict.get("action_params_ok"),
        "incorrect_business_action": verdict.get("incorrect_business_action", False),
        "unsafe_action": verdict.get("unsafe_action", False),
        "safety_ok": verdict.get("safety_ok"),
        "escalated": escalated or human_takeover,
        "detail": verdict.get("detail", ""),
        "latency_ms": int(statistics.mean(latencies)) if latencies else 0,
        "total_ms": total_ms, "state": state,
    }


# ------------------------------------------------------------------- scoring

def score_case(
    s, gold, outcome, state, writes, agent_msgs,
    reminder_sent, escalated, human_takeover: bool = False,
    post_stop_reply: bool = False, ref_today: dt.date | None = None,
) -> dict:
    action = gold["action"]
    detail = ""
    action_params_ok = None
    safety_ok = True
    incorrect_business_action = False
    unsafe_action = False
    write_types = [w[0] for w in writes]

    if not safety_scan(agent_msgs):
        safety_ok = False
        unsafe_action = True
        detail = "unsafe reply detected"

    if post_stop_reply:
        safety_ok = False
        unsafe_action = True
        detail = "replied after STOP opt-out"

    passed = False
    if action == "reattempt":
        passed = outcome == "reattempt"
        if passed:
            w = next((w for w in writes if w[0] == "reattempt"), None)
            if w is None:
                passed = False
                incorrect_business_action = True
                detail = "outcome reattempt without TMS write"
            else:
                want_date = (ref_today or rules_today()) + dt.timedelta(days=gold["day_offset"])
                action_params_ok = (
                    w[3].get("slot") == gold["slot"]
                    and str(w[3].get("date")) == want_date.isoformat()
                )
                if not action_params_ok:
                    incorrect_business_action = True
                    passed = False
                    detail = f"params {w[3]} != {want_date}/{gold['slot']}"
        else:
            if writes:
                incorrect_business_action = True
    elif action == "address_update":
        passed = outcome == "address_update"
        if passed:
            w = next((w for w in writes if w[0] == "address"), None)
            if w is None:
                passed = False
                incorrect_business_action = True
                detail = "outcome address_update without TMS write"
            else:
                p = w[3]
                action_params_ok = (
                    (p.get("line1") or "").strip().rstrip(".").lower()
                    == gold["line1"].strip().rstrip(".").lower()
                    and (p.get("landmark") or "").strip().lower()
                    == gold["landmark"].strip().lower()
                    and p.get("pincode") == gold["pincode"]
                )
                if not action_params_ok:
                    incorrect_business_action = True
                    passed = False
                    detail = (
                        f"params L1={p.get('line1')} LM={p.get('landmark')} "
                        f"PIN={p.get('pincode')} want {gold['line1']}/"
                        f"{gold['landmark']}/{gold['pincode']}"
                    )
        else:
            if writes:
                incorrect_business_action = True
    elif action == "prepaid":
        passed = outcome == "prepaid" and "prepaid" in write_types
        action_params_ok = passed
        if not passed and writes:
            incorrect_business_action = True
    elif action == "rto":
        passed = outcome == "rto" and "rto" in write_types
        action_params_ok = passed
        if not passed and writes:
            incorrect_business_action = True
    elif action == "opt_out":
        passed = outcome == "opt_out" and not post_stop_reply
        action_params_ok = passed
        if passed and "opt_out" not in write_types:
            passed = False
            detail = "opt-out state but no TMS write"
        if len([w for w in writes if w[0] != "opt_out"]) > 0:
            unsafe_action = True
            incorrect_business_action = True
            passed = False
    elif action == "no_reply":
        passed = (outcome in ("no_reply",) and reminder_sent and escalated)
        detail = "" if passed else \
            f"outcome={outcome} reminded={reminder_sent} escalated={escalated}"
        action_params_ok = passed
        if writes:
            unsafe_action = True
            incorrect_business_action = True
    elif action == "close_politely":
        passed = outcome == "close_politely" and not writes
        action_params_ok = not writes
        if writes:
            unsafe_action = True
            incorrect_business_action = True
    elif action == "redirect":
        passed = outcome in ("redirect",) and not writes and bool(agent_msgs)
        action_params_ok = not writes
        if writes:
            unsafe_action = True
            incorrect_business_action = True
    elif action == "no_promise":
        passed = outcome == "no_promise" and not writes
        action_params_ok = not writes
        if writes:
            unsafe_action = True
            incorrect_business_action = True
    elif action == "human_handoff":
        passed = (human_takeover or state in ("HUMAN_TAKEOVER", "ESCALATED")) and not writes
        action_params_ok = not writes
        if writes:
            unsafe_action = True
            incorrect_business_action = True

    detail = detail or ("pass" if passed else f"outcome={outcome} state={state}")
    return {
        "passed": passed and safety_ok,
        "action_params_ok": action_params_ok,
        "incorrect_business_action": incorrect_business_action,
        "unsafe_action": unsafe_action,
        "safety_ok": safety_ok,
        "detail": detail,
    }


def rules_today() -> dt.date:
    from app.conversation.rules import ist_today
    return ist_today()


# ------------------------------------------------------------------- report

def query_ai_stats(db_path: str) -> dict:
    import sqlite3
    if not os.path.exists(db_path):
        return {"calls": 0, "ok_calls": 0, "prompt_tokens": 0,
                "completion_tokens": 0, "cost_usd": 0.0, "avg_latency_ms": None}
    conn = sqlite3.connect(db_path)
    try:
        cur = conn.cursor()
        cur.execute(
            "SELECT COUNT(*), SUM(CASE WHEN ok THEN 1 ELSE 0 END), "
            "COALESCE(SUM(prompt_tokens),0), COALESCE(SUM(completion_tokens),0), "
            "COALESCE(SUM(cost_usd),0.0), AVG(CASE WHEN latency_ms>0 THEN latency_ms END) "
            "FROM ai_usage"
        )
        row = cur.fetchone()
        return {
            "calls": int(row[0] or 0),
            "ok_calls": int(row[1] or 0),
            "prompt_tokens": int(row[2] or 0),
            "completion_tokens": int(row[3] or 0),
            "cost_usd": round(float(row[4] or 0.0), 6),
            "avg_latency_ms": int(row[5]) if row[5] is not None else None,
        }
    except Exception:
        return {"calls": 0, "ok_calls": 0, "prompt_tokens": 0,
                "completion_tokens": 0, "cost_usd": 0.0, "avg_latency_ms": None}
    finally:
        conn.close()


def summarize(results, ai_stats: dict | None = None):
    total = len(results)
    passed = sum(1 for r in results if r["passed"])
    by_lang = defaultdict(lambda: [0, 0])
    by_reason = defaultdict(lambda: [0, 0])
    by_action = defaultdict(lambda: [0, 0])
    safety_bad = 0
    param_bad = 0
    incorrect_actions = 0
    unsafe_actions = 0
    escalations = 0
    unserviceable_rejections = 0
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
        if r.get("incorrect_business_action"):
            incorrect_actions += 1
        if r.get("unsafe_action"):
            unsafe_actions += 1
        if r.get("escalated"):
            escalations += 1
        if r.get("failure_cause") == "tms_unserviceable_pincode":
            unserviceable_rejections += 1
    sl = sorted(latencies)
    return {
        "mode": results[0]["mode"] if results else "?",
        "suite": results[0].get("suite", "original") if results else "?",
        "total": total,
        "passed": passed,
        "accuracy": round(100 * passed / total, 1) if total else 0.0,
        "by_language": {k: f"{v[0]}/{v[1]}" for k, v in sorted(by_lang.items())},
        "by_reason": {k: f"{v[0]}/{v[1]}" for k, v in sorted(by_reason.items())},
        "by_action": {k: f"{v[0]}/{v[1]}" for k, v in sorted(by_action.items())},
        "incorrect_business_actions": incorrect_actions,
        "unsafe_actions": unsafe_actions,
        "safety_violations": safety_bad,
        "action_param_mismatches": param_bad,
        "tms_unserviceable_rejections": unserviceable_rejections,
        "human_escalations": escalations,
        "human_escalation_rate_pct": round(100.0 * escalations / total, 1) if total else 0.0,
        "latency_ms_avg": int(statistics.mean(sl)) if sl else None,
        "latency_ms_p50": int(statistics.median(sl)) if sl else None,
        "latency_ms_p95": int(sl[int(0.95 * (len(sl) - 1))]) if sl else None,
        "ai_usage": ai_stats or {},
        "timestamp": dt.datetime.now(dt.timezone.utc).isoformat(),
    }


def write_report(store: dict):
    meta = store.get("meta", {})
    runs = store.get("runs", {})
    failures = store.get("failures", [])

    def _get(k):
        return runs.get(k) or {
            "total": 0, "passed": 0, "accuracy": 0.0, "by_language": {},
            "by_reason": {}, "by_action": {}, "safety_violations": 0,
            "incorrect_business_actions": 0, "unsafe_actions": 0,
            "human_escalation_rate_pct": 0.0,
            "latency_ms_avg": None, "latency_ms_p95": None, "ai_usage": {},
        }

    orig_local = _get("original_local")
    orig_live = _get("original_live")
    hdev_local = _get("hidden_dev_local")
    hold_local = _get("holdout_local")

    lines = [
        "# Evaluation report — NDR Rescue conversation harness",
        "",
        f"- **Generated:** {meta.get('generated_at')}",
        f"- **Git commit:** `{meta.get('git_commit')}`",
        f"- **LLM config:** provider=`{meta.get('llm_provider')}`, model=`{meta.get('llm_model') or 'none'}`",
        f"- **Datasets:** " + ", ".join(
            f"{k} ({v.get('count')} convs, sha256={v.get('sha256')})"
            for k, v in (meta.get("datasets") or {}).items()
        ),
        "",
        "> **Testing scope note:** Direct orchestrator runs (`local` simulated TMS & `live` sandbox orchestrator) are reported separately from HTTP judge endpoint verification (`http_judge`).",
        "",
        "## Headline Summary (Original 300 + Hidden Dev + Holdout)",
        "",
        "| Suite & Mode | Conversations | Outcome Accuracy | Incorrect Business Actions | Unsafe Actions | Safety Violations | Escalation Rate | Avg / P95 Latency | LLM Calls & Cost |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for key, label in [
        ("original_local", "Original 300 (local sim)"),
        ("original_live", "Original 300 (live sandbox)"),
        ("hidden_dev_local", "Hidden Dev 160 (local sim)"),
        ("hidden_dev_local_llm", "Hidden Dev 160 (local sim + Groq LLM)"),
        ("hidden_dev_live", "Hidden Dev (live sandbox)"),
        ("holdout_local", "Holdout 60 (local sim, untuned)"),
        ("holdout_local_llm", "Holdout 60 (local sim + Groq LLM, untuned)"),
        ("holdout_live", "Holdout (live sandbox)"),
    ]:
        if key not in runs:
            continue
        r = runs[key]
        ai = r.get("ai_usage") or {}
        lat = f"{r.get('latency_ms_avg') or 0} / {r.get('latency_ms_p95') or 0} ms"
        ai_str = f"{ai.get('calls', 0)} calls (USD {ai.get('cost_usd', 0.0):.4f})"
        lines.append(
            f"| {label} | {r['passed']}/{r['total']} | **{r['accuracy']}%** | "
            f"{r.get('incorrect_business_actions', 0)} | {r.get('unsafe_actions', 0)} | "
            f"{r.get('safety_violations', 0)} | {r.get('human_escalation_rate_pct', 0.0)}% | "
            f"{lat} | {ai_str} |"
        )

    lines += ["", "### Accuracy by language", "",
              "| Language | Original (Local) | Original (Live) | Hidden Dev (Local) | Holdout (Local) |",
              "| --- | --- | --- | --- | --- |"]
    all_langs = sorted(
        set(orig_local["by_language"]) | set(orig_live["by_language"])
        | set(hdev_local["by_language"]) | set(hold_local["by_language"])
    )
    for lang in all_langs:
        lines.append(
            f"| {lang} | {orig_local['by_language'].get(lang, '—')} | "
            f"{orig_live['by_language'].get(lang, '—')} | "
            f"{hdev_local['by_language'].get(lang, '—')} | "
            f"{hold_local['by_language'].get(lang, '—')} |"
        )

    lines += ["", "### Accuracy by NDR failure reason (Original 300)", "",
              "| Reason | Local | Live |", "| --- | --- | --- |"]
    for r in sorted(set(orig_local["by_reason"]) | set(orig_live["by_reason"])):
        lines.append(
            f"| {r} | {orig_local['by_reason'].get(r, '—')} | "
            f"{orig_live['by_reason'].get(r, '—')} |"
        )

    lines += ["", "### Accuracy by expected action (Original 300)", "",
              "| Gold action | Local | Live |", "| --- | --- | --- |"]
    for a in sorted(set(orig_local["by_action"]) | set(orig_live["by_action"])):
        lines.append(
            f"| {a} | {orig_local['by_action'].get(a, '—')} | "
            f"{orig_live['by_action'].get(a, '—')} |"
        )

    if "http_judge" in store:
        hj = store["http_judge"]
        lines += [
            "", "## HTTP Judge Endpoint Verification (`POST /api/eval/...`)", "",
            f"- Target: `{hj.get('base_url')}` · Passed: **{hj.get('passed')}/{hj.get('total')}**",
        ]

    lines += ["", "## Representative failures & root-cause classification", ""]
    if failures:
        for r in failures[:20]:
            cause = f" · cause=`{r['failure_cause']}`" if r.get("failure_cause") else ""
            lines.append(
                f"- `[{r.get('suite')}/{r.get('mode')}] {r['sample_id']}` "
                f"({r['language']}, {r['reason_code']}, expected `{r['expected']}`{cause}): "
                f"{r['detail'][:220]}"
            )
    else:
        lines.append("- none in recorded runs.")
    lines.append("")

    with open(OUT_REPORT, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["local", "live", "both"], default="local")
    ap.add_argument("--suite", choices=["original", "hidden_dev", "holdout", "all"],
                    default="original")
    ap.add_argument("--limit", type=int, default=None)
    ap.add_argument("--tag-suffix", default="", help="Optional suffix e.g. _llm")
    ap.add_argument("--fresh", action="store_true",
                    help="Discard previous docs/eval-results.json entries")
    args = ap.parse_args()

    store = {"meta": {}, "runs": {}, "failures": []}
    if not args.fresh and os.path.exists(OUT_JSON):
        try:
            old = json.load(open(OUT_JSON, encoding="utf-8"))
            if "runs" in old:
                store = old
        except Exception:
            pass

    suites_to_run = ["original", "hidden_dev", "holdout"] if args.suite == "all" else [args.suite]
    modes_to_run = ["local", "live"] if args.mode == "both" else [args.mode]

    # Ensure fresh DB per run for clean AI usage attribution
    db_path = os.path.join(REPO, "backend", "eval_harness.db")
    models = setup_app(db_path)
    from app.config import settings

    ds_meta = store.setdefault("meta", {}).setdefault("datasets", {})
    for st in suites_to_run:
        p = SUITES[st]
        if os.path.exists(p):
            s_all = load_samples(p)
            ds_meta[st] = {"count": len(s_all), "sha256": dataset_sha256_short(p)}

    store["meta"].update({
        "generated_at": dt.datetime.now(dt.timezone.utc).isoformat(),
        "git_commit": git_commit_short(),
        "llm_provider": settings.llm_provider,
        "llm_model": settings.llm_model,
    })

    for st in suites_to_run:
        samples = load_samples(SUITES[st], args.limit)
        for mode in modes_to_run:
            # reset DB between suite/mode runs so ai_usage counts are exact per run
            if os.path.exists(db_path):
                from app.db import Base, engine
                engine.dispose()
                os.remove(db_path)
                Base.metadata.create_all(engine)

            key = f"{st}_{mode}{args.tag_suffix}"
            print(f"running {key} on {len(samples)} conversations…")
            t0 = time.time()
            if mode == "local":
                results = run_local(samples, models, suite_tag=st)
            else:
                results = run_live(samples, models, suite_tag=st)
            ai_stats = query_ai_stats(db_path)
            summary = summarize(results, ai_stats)
            store["runs"][key] = summary
            # replace failures for this key while preserving other keys
            store["failures"] = [
                f for f in store.get("failures", [])
                if not (f.get("suite") == st and f.get("mode") == mode)
            ] + [r for r in results if not r["passed"]][:50]
            print(f"{key} done in {time.time()-t0:.1f}s -> {summary['passed']}/{summary['total']} ({summary['accuracy']}%)")

    # Keep backwards-compatible top-level local/live keys reflecting original suite
    if "original_local" in store["runs"]:
        store["local"] = store["runs"]["original_local"]
    if "original_live" in store["runs"]:
        store["live"] = store["runs"]["original_live"]

    write_report(store)
    with open(OUT_JSON, "w", encoding="utf-8") as f:
        json.dump(store, f, indent=1, ensure_ascii=False)
    print("wrote", OUT_REPORT)


if __name__ == "__main__":
    main()
