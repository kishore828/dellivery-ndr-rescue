"""Shared test fixtures: temp DB, fake TMS, app client."""
from __future__ import annotations

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import pytest

# must set env BEFORE importing app modules
os.environ["DATABASE_URL"] = "sqlite:///./test_ndr.db"
os.environ["EVAL_ENABLED"] = "true"
os.environ["ADMIN_PASSWORD"] = "test-admin"
os.environ["APP_SECRET"] = "test-secret-key-for-tests-only"
os.environ["LLM_PROVIDER"] = "none"
os.environ["TMS_API_KEY"] = "tms_test_key_000"
os.environ["REMINDER_AFTER_MIN"] = "60"
os.environ["ESCALATE_AFTER_MIN"] = "120"

from fastapi.testclient import TestClient  # noqa: E402

from app import db as appdb  # noqa: E402
from app.db import Base  # noqa: E402
from app import models  # noqa: E402,F402  (registers tables on Base.metadata)


@pytest.fixture()
def fresh_db(monkeypatch):
    """Fresh file-backed SQLite (WAL needs a file); engine disposed first so no
    pooled connection keeps pointing at a deleted inode."""
    appdb.engine.dispose()
    # drop cached TmsClient instances: their per-thread httpx clients hold
    # transports bound to expired respx routers from earlier tests
    from app import services as _svc
    with _svc._clients_lock:
        _svc._clients.clear()
    from app.tms.ratelimit import get_rate_limiter
    get_rate_limiter().clear()
    from app.conversation.llm import reset_provider_cache
    reset_provider_cache()
    for f in ("./test_ndr.db", "./test_ndr.db-wal", "./test_ndr.db-shm"):
        if os.path.exists(f):
            os.remove(f)
    Base.metadata.drop_all(appdb.engine)
    Base.metadata.create_all(appdb.engine)
    yield appdb
    Base.metadata.drop_all(appdb.engine)
    appdb.engine.dispose()


@pytest.fixture()
def client(fresh_db, monkeypatch):
    from app.main import app
    # no background polling/scheduler during tests (keeps respx in control)
    monkeypatch.setattr("app.main.start_background_tasks", lambda a: None)
    with TestClient(app) as c:
        yield c


class FakeTms:
    """In-memory TMS double implementing the sandbox surface."""

    def __init__(self, key="tms_test_key_000", fail_next=0):
        self.key = key
        self.ndr: dict[str, dict] = {}
        self.shipments: dict[str, dict] = {}
        self.writes: list[tuple] = []      # (method, awb, key, payload)
        self.seen_idempotency: dict[str, dict] = {}
        self.fail_next = fail_next         # next N write calls raise 500
        self.drop_response = 0             # next N writes succeed but "lose" resp

    # ----- helpers
    def seed_ndr(self, awb="DLVTEST100000", reason="CUSTOMER_NOT_REACHABLE",
                 lang="en", name="Test Kumar", phone="9167021521",
                 city="Mumbai", pincode="400013", brand="boAt"):
        ndr_id = "NDR" + awb[-6:]
        ev = {
            "ndr_id": ndr_id, "awb": awb, "brand": brand,
            "reason_code": reason,
            "courier_remark": "Phone switched off, no answer at door",
            "attempt_no": 1, "attempted_at": "2026-12-21T10:00:00.000Z",
            "payment_mode": "COD", "cod_amount": 499,
            "customer": {"name": name, "phone": phone,
                         "preferred_language": lang if lang != "hinglish" else None},
            "address": {"line1": "108, Civil Lines", "city": city,
                        "pincode": pincode},
            "items": [{"sku": "SKU1", "name": "Kurta", "qty": 1}],
        }
        self.ndr[ndr_id] = ev
        self.shipments[awb] = {
            "awb": awb, "brand": brand, "status": "NDR",
            "payment_mode": "COD", "cod_amount": 499,
            "address": {"line1": "108, Civil Lines", "city": city,
                        "pincode": pincode},
            "next_attempt": None, "opted_out": False, "payment_link": None,
            "timeline": [{"at": ev["attempted_at"], "event": "DELIVERY_FAILED",
                          "detail": reason}],
        }
        return ev

    def _tl(self, awb, event, detail):
        self.shipments[awb]["timeline"].append(
            {"at": "2026-12-21T11:00:00.000Z", "event": event, "detail": detail})

    # ----- client-shaped methods (used directly by rules/actions)
    def get_pincode(self, pincode):
        status, payload = self.handle("GET", f"/v1/pincodes/{pincode}",
                                      auth=f"Bearer {self.key}")
        if status != 200:
            raise RuntimeError(f"pincode {status}")
        return payload

    def get_shipment(self, awb):
        status, payload = self.handle("GET", f"/v1/shipments/{awb}",
                                      auth=f"Bearer {self.key}")
        if status != 200:
            raise RuntimeError(f"shipment {status}")
        return payload

    def reattempt(self, awb, date, slot, note, key):
        return self.handle("POST", f"/v1/shipments/{awb}/reattempt",
                           {"date": date, "slot": slot, "note": note}, key,
                           auth=f"Bearer {self.key}")[1]

    def update_address(self, awb, line1, landmark, city, pincode, key):
        return self.handle("POST", f"/v1/shipments/{awb}/address",
                           {"line1": line1, "landmark": landmark,
                            "city": city, "pincode": pincode}, key,
                           auth=f"Bearer {self.key}")[1]

    def switch_prepaid(self, awb, key):
        return self.handle("POST", f"/v1/shipments/{awb}/payment-mode",
                           {"mode": "prepaid"}, key,
                           auth=f"Bearer {self.key}")[1]

    def confirm_rto(self, awb, reason, key):
        return self.handle("POST", f"/v1/shipments/{awb}/rto",
                           {"reason": reason}, key,
                           auth=f"Bearer {self.key}")[1]

    def opt_out(self, awb, key):
        return self.handle("POST", f"/v1/shipments/{awb}/opt-out", {}, key,
                           auth=f"Bearer {self.key}")[1]

    # ----- surface used by TmsClient via respx (see integration tests)
    def handle(self, method: str, path: str, body=None,
               idem: str | None = None, auth: str = ""):
        """Return (status, json) for a request; mimics sandbox behavior."""
        from urllib.parse import urlparse, parse_qs
        if auth != f"Bearer {self.key}" and not path.startswith("/v1/sandbox"):
            return 401, {"error": {"code": "AUTH",
                                   "message": "invalid api key"}}
        u = urlparse(path)
        p = u.path
        q = parse_qs(u.query)
        if self.fail_next > 0:
            self.fail_next -= 1
            return 500, {"error": {"code": "INTERNAL",
                                   "message": "Upstream timeout"}}
        if p == "/v1/ndr":
            if "awb" in q:
                awb = q["awb"][0]
                for ev in self.ndr.values():
                    if ev["awb"] == awb:
                        return 200, {"data": [ev], "page": 1, "per_page": 50,
                                     "total": 1, "next_page": None}
                return 200, {"data": [], "page": 1, "per_page": 50, "total": 0,
                             "next_page": None}
            page = int(q.get("page", ["1"])[0])
            per = int(q.get("per_page", ["50"])[0])
            data = list(self.ndr.values())
            lo, hi = (page - 1) * per, page * per
            return 200, {"data": data[lo:hi], "page": page, "per_page": per,
                         "total": len(data),
                         "next_page": (page + 1) if hi < len(data) else None}
        if p.startswith("/v1/pincodes/"):
            pin = p.rsplit("/", 1)[1]
            if len(pin) != 6 or not pin.isdigit():
                return 200, {"pincode": pin, "valid": False,
                             "serviceable": False}
            serviceable = pin not in ("000000", "999999")
            return 200, {"pincode": pin, "valid": True,
                         "serviceable": serviceable}
        if p.startswith("/v1/shipments/") and method == "GET":
            awb = p.rsplit("/", 1)[1]
            if awb not in self.shipments:
                return 404, {"error": {"code": "NOT_FOUND",
                                       "message": "unknown awb"}}
            return 200, self.shipments[awb]
        if method == "POST":
            if self.drop_response > 0:
                self.drop_response -= 1
                self._do_write(p, body, idem)
                return 500, {"error": {"code": "INTERNAL",
                                       "message": "response lost"}}
            return self._do_write(p, body, idem)
        return 404, {"error": {"code": "NOT_FOUND", "message": "no route"}}

    def _do_write(self, p, body, idem):
        parts = p.strip("/").split("/")
        awb = parts[2]
        action = parts[3]
        if awb not in self.shipments:
            return 404, {"error": {"code": "NOT_FOUND", "message": "unknown"}}
        # idempotency dedup: same key+action returns cached (no side effect)
        if idem and (idem, action) in self.seen_idempotency:
            return 200, self.seen_idempotency[(idem, action)]
        self.writes.append((action, awb, idem, body))
        if action == "reattempt":
            self.shipments[awb]["status"] = "REATTEMPT_SCHEDULED"
            self.shipments[awb]["next_attempt"] = {"date": body["date"],
                                                   "slot": body["slot"]}
            self._tl(awb, "REATTEMPT_SCHEDULED",
                     f"{body['date']} {body['slot']}: {body.get('note','')}")
            resp = {"awb": awb, "status": "REATTEMPT_SCHEDULED",
                    "next_attempt": self.shipments[awb]["next_attempt"],
                    "opted_out": False}
        elif action == "address":
            self.shipments[awb]["address"].update({
                "line1": body["line1"], "landmark": body.get("landmark", ""),
                "pincode": body["pincode"]})
            self._tl(awb, "ADDRESS_UPDATED", body["pincode"])
            resp = {"awb": awb, "status": "NDR",
                    "address": self.shipments[awb]["address"],
                    "opted_out": False}
        elif action == "payment-mode":
            self.shipments[awb]["payment_mode"] = "PREPAID_PENDING"
            link = f"https://pay.dellivery.example/{awb}"
            self.shipments[awb]["payment_link"] = link
            self._tl(awb, "PREPAID_PENDING", link)
            resp = {"awb": awb, "status": "NDR",
                    "payment_mode": "PREPAID_PENDING", "payment_link": link,
                    "opted_out": False}
        elif action == "rto":
            self.shipments[awb]["status"] = "RTO_CONFIRMED"
            self._tl(awb, "RTO_CONFIRMED", body.get("reason", ""))
            resp = {"awb": awb, "status": "RTO_CONFIRMED", "opted_out": False}
        elif action == "opt-out":
            self.shipments[awb]["opted_out"] = True
            self._tl(awb, "OPTED_OUT", "")
            resp = {"awb": awb, "status": "NDR", "opted_out": True}
        else:
            return 404, {"error": {"code": "NOT_FOUND", "message": "no route"}}
        if idem:
            self.seen_idempotency[(idem, action)] = resp
        return 200, resp


@pytest.fixture()
def fake_tms():
    return FakeTms()


@pytest.fixture()
def wired_client(client, fake_tms, monkeypatch):
    """TestClient wired so that every TMS HTTP call is routed to fake_tms.

    Uses respx to intercept httpx traffic of the real TmsClient."""
    import respx
    import httpx

    base = "https://d2fx6o52qv8n2b.cloudfront.net"
    from app.services import get_or_create_default_tenant, _inmem_keys
    from app.db import session_scope

    with respx.mock(base_url=base, assert_all_called=False) as mock:
        def _route(request):
            path = request.url.path + (
                "?" + request.url.query.decode() if request.url.query else "")
            body = None
            if request.content:
                import json as _json
                try:
                    body = _json.loads(request.content)
                except Exception:
                    body = {}
            idem = request.headers.get("Idempotency-Key")
            auth = request.headers.get("Authorization", "")
            status, payload = fake_tms.handle(request.method, path, body, idem,
                                             auth)
            return httpx.Response(status, json=payload)

        mock.route(path__startswith="/v1").mock(side_effect=_route)

        with session_scope() as db:
            tenant = get_or_create_default_tenant(db)
        _inmem_keys[tenant.id] = "tms_test_key_000"

        yield client, fake_tms, tenant


@pytest.fixture()
def ops_session(client):
    r = client.post("/api/ops/login",
                    json={"username": "admin", "password": "test-admin"})
    assert r.status_code == 200
    return r
