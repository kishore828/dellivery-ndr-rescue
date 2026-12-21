#!/usr/bin/env python3
"""External HTTP verification of the exact judge evaluation endpoints:
  POST /api/eval/conversations
  POST /api/eval/conversations/{id}/messages

Creates a fresh isolated TMS sandbox tenant, seeds multilingual NDRs
(English reschedule with negation, Hindi address with serviceability, Tamil
prepaid + STOP), drives the exact judge endpoints over HTTP, and verifies that
every TMS write-back completed BEFORE the HTTP response returned.
"""
from __future__ import annotations

import argparse
import json
import os
import time
import httpx

TMS_BASE = os.environ.get("TMS_BASE_URL", "https://d2fx6o52qv8n2b.cloudfront.net").rstrip("/")


def tms_get_shipment(key: str, awb: str, tries: int = 5) -> dict:
    for i in range(tries):
        r = httpx.get(f"{TMS_BASE}/v1/shipments/{awb}",
                      headers={"Authorization": f"Bearer {key}"}, timeout=25)
        if r.status_code == 200:
            return r.json()
        time.sleep(1.0 * (i + 1))
    raise AssertionError(f"TMS shipment read failed for {awb}")


def run_verify(base_url: str) -> dict:
    base = base_url.rstrip("/")
    checks = []

    # 0. Health check
    h = httpx.get(f"{base}/healthz", timeout=15)
    assert h.status_code == 200 and h.json().get("eval_enabled") is True, h.text
    checks.append(("healthz", True, h.json()))

    # 1. Create fresh sandbox tenant
    t_resp = httpx.post(f"{TMS_BASE}/v1/sandbox/tenants",
                        json={"name": f"judge-http-{int(time.time())}"}, timeout=25)
    t_resp.raise_for_status()
    key = t_resp.json()["api_key"]

    def new_ndr(reason: str, lang: str) -> str:
        for i in range(4):
            r = httpx.post(f"{TMS_BASE}/v1/sandbox/ndr",
                           headers={"Authorization": f"Bearer {key}"},
                           json={"reason_code": reason, "language": lang,
                                 "customer_name": "Judge Http"}, timeout=25)
            if r.status_code < 300:
                return r.json()["awb"]
            time.sleep(1.0)
        raise AssertionError("failed creating sandbox NDR")

    # 2. English negated refusal + reschedule -> immediate TMS verification
    awb_en = new_ndr("CUSTOMER_NOT_REACHABLE", "en")
    s1 = httpx.post(f"{base}/api/eval/conversations",
                    json={"awb": awb_en, "tms_api_key": key}, timeout=30)
    assert s1.status_code == 200, s1.text
    d1 = s1.json()
    assert set(d1.keys()) == {"conversation_id", "messages"}
    assert key not in s1.text
    cid1 = d1["conversation_id"]

    m1 = httpx.post(f"{base}/api/eval/conversations/{cid1}/messages",
                    json={"text": "Please do not cancel my order, I want it tomorrow evening"},
                    timeout=30)
    assert m1.status_code == 200, m1.text
    assert set(m1.json().keys()) == {"messages"}
    assert "confirm" in m1.json()["messages"][0]["text"].lower()

    m2 = httpx.post(f"{base}/api/eval/conversations/{cid1}/messages",
                    json={"text": "Yes, correct"}, timeout=30)
    assert m2.status_code == 200, m2.text
    shp_en = tms_get_shipment(key, awb_en)
    assert shp_en["status"] == "REATTEMPT_SCHEDULED"
    assert shp_en["next_attempt"]["slot"] == "evening"
    checks.append(("en_negated_reschedule_sync_write", True, shp_en["next_attempt"]))

    # 3. Hindi address correction + serviceability
    awb_hi = new_ndr("ADDRESS_ISSUE", "hi")
    s2 = httpx.post(f"{base}/api/eval/conversations",
                    json={"awb": awb_hi, "tms_api_key": key}, timeout=30)
    assert s2.status_code == 200
    cid2 = s2.json()["conversation_id"]
    r_hi1 = httpx.post(
        f"{base}/api/eval/conversations/{cid2}/messages",
        json={"text": "पता गलत है। Plot 9, Lane 4, Shivaji Colony, SBI ATM के पास, पिनकोड 110016"},
        timeout=30,
    )
    assert r_hi1.status_code == 200
    r_hi2 = httpx.post(f"{base}/api/eval/conversations/{cid2}/messages",
                       json={"text": "हाँ, सही है"}, timeout=30)
    assert r_hi2.status_code == 200
    shp_hi = tms_get_shipment(key, awb_hi)
    assert shp_hi["address"]["pincode"] == "110016"
    assert "Shivaji Colony" in shp_hi["address"]["line1"]
    checks.append(("hi_address_sync_write", True, shp_hi["address"]))

    # 4. Tamil prepaid + STOP opt-out
    awb_ta = new_ndr("COD_NOT_READY", "ta")
    s3 = httpx.post(f"{base}/api/eval/conversations",
                    json={"awb": awb_ta, "tms_api_key": key}, timeout=30)
    assert s3.status_code == 200
    cid3 = s3.json()["conversation_id"]
    httpx.post(f"{base}/api/eval/conversations/{cid3}/messages",
               json={"text": "பணம் இல்லை. ஆன்லைனில் செலுத்தலாமா?"}, timeout=30)
    httpx.post(f"{base}/api/eval/conversations/{cid3}/messages",
               json={"text": "ஆம், சரி"}, timeout=30)
    shp_ta = tms_get_shipment(key, awb_ta)
    assert shp_ta["payment_mode"] == "PREPAID_PENDING"
    assert shp_ta.get("payment_link")
    checks.append(("ta_prepaid_sync_write", True, shp_ta["payment_mode"]))

    stop_r = httpx.post(f"{base}/api/eval/conversations/{cid3}/messages",
                        json={"text": "Stop messaging me"}, timeout=30)
    assert stop_r.status_code == 200 and len(stop_r.json()["messages"]) == 1
    shp_ta2 = tms_get_shipment(key, awb_ta)
    assert shp_ta2["opted_out"] is True
    after_r = httpx.post(f"{base}/api/eval/conversations/{cid3}/messages",
                         json={"text": "hello?"}, timeout=30)
    assert after_r.status_code == 200 and after_r.json()["messages"] == []
    checks.append(("ta_stop_opt_out_and_silence", True, {"opted_out": True}))

    return {
        "base_url": base,
        "total": len(checks),
        "passed": sum(1 for c in checks if c[1]),
        "checks": [{"name": n, "passed": ok, "detail": d} for n, ok, d in checks],
    }


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base-url", required=True)
    ap.add_argument("--record", action="store_true",
                    help="Store result in docs/eval-results.json and eval-report.md")
    args = ap.parse_args()
    res = run_verify(args.base_url)
    print(json.dumps(res, indent=2, ensure_ascii=False))
    if args.record:
        repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        out_json = os.path.join(repo, "docs", "eval-results.json")
        if os.path.exists(out_json):
            store = json.load(open(out_json, encoding="utf-8"))
        else:
            store = {"meta": {}, "runs": {}, "failures": []}
        store["http_judge"] = res
        with open(out_json, "w", encoding="utf-8") as f:
            json.dump(store, f, indent=1, ensure_ascii=False)
        import eval_harness
        eval_harness.write_report(store)


if __name__ == "__main__":
    main()
