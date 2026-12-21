"""Live end-to-end tests against the real TMS sandbox.

Run explicitly:  pytest tests/e2e -m live -q
These create their own fresh sandbox tenants; AWBs and NDR ids differ from the
development tenant. Rate limits are honoured by the shared client limiter.
"""
from __future__ import annotations

import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

pytestmark = pytest.mark.live

BASE = os.environ.get("TMS_BASE_URL",
                      "https://d2fx6o52qv8n2b.cloudfront.net").rstrip("/")


@pytest.fixture(scope="module")
def live_env():
    from app.config import settings as _settings
    from app.db import Base, engine
    from app import models  # noqa
    # conftest.py froze settings at import; patch them directly for live mode
    _settings.tms_api_key = ""              # self-provision a fresh tenant
    _settings.eval_enabled = True
    _settings.reminder_after_min = 1
    _settings.escalate_after_min = 2
    _settings.llm_provider = "none"
    _settings.app_secret = "e2e-live-secret"
    _settings.admin_password = "e2e-admin"
    for suffix in ("", "-wal", "-shm"):
        f = "./e2e_live.db" + suffix
        if os.path.exists(f):
            os.remove(f)
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    from fastapi.testclient import TestClient
    from app.main import app
    # no background poll loop: it would burn the fresh tenant's 30 req/min
    # window on a full 2000-NDR initial poll before any test runs
    monkey = pytest.MonkeyPatch()
    monkey.setattr("app.main.start_background_tasks", lambda a: None)
    with TestClient(app) as c:
        yield c
    monkey.undo()
    Base.metadata.drop_all(engine)
    engine.dispose()


def _tms_get_shipment(base, key, awb, tries=5):
    """Read a shipment with retries — the sandbox throws random 500s."""
    import httpx
    import time
    last = {}
    for i in range(tries):
        r = httpx.get(f"{base}/v1/shipments/{awb}",
                      headers={"Authorization": f"Bearer {key}"}, timeout=30)
        if r.status_code == 200:
            return r.json()
        last = {"status": r.status_code, "body": r.text[:200]}
        time.sleep(1.2 * (i + 1))
    raise AssertionError(f"TMS read failed after {tries} tries: {last}")


def _new_tenant_key(name):
    import httpx
    r = httpx.post(f"{BASE}/v1/sandbox/tenants", json={"name": name},
                   timeout=30)
    r.raise_for_status()
    return r.json()["api_key"]


def test_eval_endpoints_full_reschedule_flow(live_env):
    """Judge contract end-to-end on a FRESH judge tenant (own AWBs)."""
    c = live_env
    key = _new_tenant_key("e2e-judge-1")
    # create an NDR in the judge tenant via the sandbox helper
    import httpx
    r = httpx.post(f"{BASE}/v1/sandbox/ndr",
                   headers={"Authorization": f"Bearer {key}"},
                   json={"reason_code": "CUSTOMER_NOT_REACHABLE",
                         "language": "en", "customer_name": "E2E Judge"},
                   timeout=30)
    r.raise_for_status()
    awb = r.json()["awb"]

    resp = c.post("/api/eval/conversations",
                  json={"awb": awb, "tms_api_key": key})
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert set(data.keys()) == {"conversation_id", "messages"}
    assert data["messages"] and "text" in data["messages"][0]
    cid = data["conversation_id"]

    r2 = c.post(f"/api/eval/conversations/{cid}/messages",
                json={"text": "day after tomorrow in the evening please"})
    assert r2.status_code == 200
    assert any("confirm" in m["text"].lower()
               for m in r2.json()["messages"])

    r3 = c.post(f"/api/eval/conversations/{cid}/messages",
                json={"text": "Yes, correct"})
    assert r3.status_code == 200

    # verify the write landed in the judge tenant on the TMS
    shp = _tms_get_shipment(BASE, key, awb)
    assert shp["status"] == "REATTEMPT_SCHEDULED"
    assert shp["next_attempt"]["slot"] == "evening"


def test_tamil_flow_and_opt_out(live_env):
    c = live_env
    key = _new_tenant_key("e2e-judge-2")
    import httpx
    r = httpx.post(f"{BASE}/v1/sandbox/ndr",
                   headers={"Authorization": f"Bearer {key}"},
                   json={"reason_code": "COD_NOT_READY", "language": "ta",
                         "customer_name": "E2E Tamil"}, timeout=30)
    awb = r.json()["awb"]
    data = c.post("/api/eval/conversations",
                  json={"awb": awb, "tms_api_key": key}).json()
    cid = data["conversation_id"]
    r2 = c.post(f"/api/eval/conversations/{cid}/messages",
                json={"text": "பணம் இல்லை. ஆன்லைனில் செலுத்தலாமா?"})
    assert r2.status_code == 200
    r3 = c.post(f"/api/eval/conversations/{cid}/messages",
                json={"text": "ஆம், சரி"})
    assert r3.status_code == 200
    shp = _tms_get_shipment(BASE, key, awb)
    assert shp["payment_mode"] == "PREPAID_PENDING"
    assert shp.get("payment_link")

    # STOP: opted out at the TMS, never messaged again
    r4 = c.post(f"/api/eval/conversations/{cid}/messages", json={"text": "STOP"})
    assert r4.status_code == 200
    shp = _tms_get_shipment(BASE, key, awb)
    assert shp["opted_out"] is True
    r5 = c.post(f"/api/eval/conversations/{cid}/messages",
                json={"text": "hello?"})
    assert r5.status_code == 200
    assert r5.json()["messages"] == []


def test_hindi_address_flow_with_serviceability(live_env):
    c = live_env
    key = _new_tenant_key("e2e-judge-3")
    import httpx
    r = httpx.post(f"{BASE}/v1/sandbox/ndr",
                   headers={"Authorization": f"Bearer {key}"},
                   json={"reason_code": "ADDRESS_ISSUE", "language": "hi",
                         "customer_name": "E2E Hindi"}, timeout=30)
    awb = r.json()["awb"]
    data = c.post("/api/eval/conversations",
                  json={"awb": awb, "tms_api_key": key}).json()
    cid = data["conversation_id"]
    r2 = c.post(f"/api/eval/conversations/{cid}/messages",
                json={"text": "पता गलत है। Plot 9, Lane 4, Shivaji Colony, "
                              "SBI ATM के पास, पिनकोड 110016"})
    assert r2.status_code == 200
    r3 = c.post(f"/api/eval/conversations/{cid}/messages",
                json={"text": "हाँ, सही है"})
    assert r3.status_code == 200
    shp = _tms_get_shipment(BASE, key, awb)
    assert shp["address"]["pincode"] == "110016"
    assert "Shivaji Colony" in shp["address"]["line1"]


def test_customer_chat_demo_and_polling(live_env):
    c = live_env
    r = c.post("/api/chat/demo", json={"reason_code": "CUSTOMER_NOT_REACHABLE",
                                       "language": "hinglish"})
    assert r.status_code == 200, r.text
    conv = r.json()
    token = conv["token"]
    r2 = c.post(f"/api/chat/{token}/messages",
                json={"text": "Parso subah theek hai"})
    assert r2.status_code == 200
    assert any("confirm" in m["text"].lower() for m in r2.json()["messages"])
    r3 = c.get(f"/api/chat/{token}/messages?since=0")
    assert r3.status_code == 200
    assert len(r3.json()["messages"]) >= 3


def test_health_and_eval_enabled(live_env):
    c = live_env
    r = c.get("/healthz")
    assert r.status_code == 200
    assert r.json()["eval_enabled"] is True
