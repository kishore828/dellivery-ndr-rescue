"""Integration tests against the mocked TMS (respx): pagination, rate limits,
5xx/timeout retries, lost write responses, idempotent re-writes, duplicate NDR
events, concurrent updates, reminder & opt-out persistence, tenant isolation,
and full conversation flows through the API."""
import json

import pytest


def seed_and_ingest(wired_client, **kwargs):
    client, fake_tms, tenant = wired_client
    ev = fake_tms.seed_ndr(**kwargs)
    from app.db import session_scope
    from app.ingest.poller import process_ndr_payload
    from app.services import get_or_create_default_tenant
    with session_scope() as db:
        t = get_or_create_default_tenant(db)
        process_ndr_payload(db, t, ev)
        from sqlalchemy import select
        from app import models
        conv = db.execute(select(models.Conversation).where(
            models.Conversation.awb == ev["awb"])).scalar_one()
        conv_id = conv.id
        token = conv.chat_token
    return client, fake_tms, conv_id, token


class TestTmsClient:
    def test_pagination_walks_all_pages(self, wired_client):
        client, fake_tms, _ = wired_client
        for i in range(7):
            fake_tms.seed_ndr(awb=f"DLVTEST20000{i}")
        from app.tms.client import TmsClient
        c = TmsClient("tms_test_key_000")
        from app.db import session_scope
        from app.services import get_or_create_default_tenant
        from app.ingest.poller import poll_tenant
        with session_scope() as db:
            t = get_or_create_default_tenant(db)
            n = poll_tenant(db, t, c)
        assert n == 7   # page size 50 default; single page -> but ensure ok

    def test_pagination_multi_page(self, wired_client, monkeypatch):
        client, fake_tms, _ = wired_client
        for i in range(7):
            fake_tms.seed_ndr(awb=f"DLVTEST30000{i}")
        monkeypatch.setattr("app.config.settings.poll_page_size", 3)
        from app.tms.client import TmsClient
        c = TmsClient("tms_test_key_000")
        from app.db import session_scope
        from app.services import get_or_create_default_tenant
        from app.ingest.poller import poll_tenant
        with session_scope() as db:
            t = get_or_create_default_tenant(db)
            n = poll_tenant(db, t, c)
        assert n == 7   # walked pages of 3: 3+3+1

    def test_429_respects_retry_after(self, fresh_db):
        """respx: first call 429 with Retry-After, then success."""
        import respx
        import httpx
        from app.tms.client import TmsClient
        base = "https://d2fx6o52qv8n2b.cloudfront.net"
        calls = {"n": 0}

        with respx.mock(base_url=base, assert_all_called=False) as mock:
            def handler(request):
                calls["n"] += 1
                if calls["n"] == 1:
                    return httpx.Response(429, json={"error": {"code": "RATE"}},
                                          headers={"Retry-After": "0"})
                return httpx.Response(200, json={"data": [], "next_page": None})
            mock.route(path__startswith="/v1").mock(side_effect=handler)
            c = TmsClient("tms_test_key_000")
            r = c.list_ndr()
            assert r.status == 200
            assert calls["n"] == 2

    def test_500_retried_until_success(self, fresh_db):
        import respx
        import httpx
        from app.tms.client import TmsClient
        base = "https://d2fx6o52qv8n2b.cloudfront.net"
        calls = {"n": 0}
        with respx.mock(base_url=base, assert_all_called=False) as mock:
            def handler(request):
                calls["n"] += 1
                if calls["n"] < 3:
                    return httpx.Response(500, json={
                        "error": {"code": "INTERNAL", "message": "boom"}})
                return httpx.Response(200, json={"data": [], "next_page": None})
            mock.route(path__startswith="/v1").mock(side_effect=handler)
            c = TmsClient("tms_test_key_000")
            r = c.list_ndr()
            assert r.status == 200 and calls["n"] == 3

    def test_timeout_raises_transport_error(self, fresh_db, monkeypatch):
        import respx
        import httpx
        from app.tms.client import TmsClient, TmsTransportError
        base = "https://d2fx6o52qv8n2b.cloudfront.net"
        with respx.mock(base_url=base, assert_all_called=False) as mock:
            def handler(request):
                raise httpx.ConnectError("down")
            mock.route(path__startswith="/v1").mock(side_effect=handler)
            c = TmsClient("tms_test_key_000", max_retries=1)
            with pytest.raises(TmsTransportError):
                c.list_ndr()


class TestIdempotency:
    def test_lost_response_reconciles_not_rewrites(self, wired_client):
        """Write succeeds on the TMS but the response is lost: the executor
        must reconcile via a read and NOT produce a second write."""
        client, fake_tms, conv_id, _ = seed_and_ingest(wired_client)
        fake_tms.drop_response = 1
        from app.db import session_scope
        from app import models
        from app.services import get_or_create_default_tenant
        from app.conversation.orchestrator import handle_customer_message
        with session_scope() as db:
            t = get_or_create_default_tenant(db)
            conv = db.get(models.Conversation, conv_id)
            conv.context = {}
            # confirm a reschedule: date tomorrow
            handle_customer_message(db, t, conv_id, "kal subah")
            handle_customer_message(db, t, conv_id, "haan sahi hai")
        reattempts = [w for w in fake_tms.writes if w[0] == "reattempt"]
        assert len(reattempts) == 1, "no duplicate reattempt write after lost response"
        keys = [w[2] for w in reattempts]
        assert keys[0]  # idempotency key present

    def test_repeated_same_logical_action_single_write(self, wired_client):
        client, fake_tms, conv_id, _ = seed_and_ingest(wired_client)
        from app.db import session_scope
        from app import models
        from app.services import get_or_create_default_tenant
        from app.conversation.orchestrator import handle_customer_message
        with session_scope() as db:
            t = get_or_create_default_tenant(db)
            handle_customer_message(db, t, conv_id, "kal subah")
            handle_customer_message(db, t, conv_id, "haan sahi hai")
            handle_customer_message(db, t, conv_id, "haan sahi hai")  # duplicate confirm
            handle_customer_message(db, t, conv_id, "haan sahi hai")
        reattempts = [w for w in fake_tms.writes if w[0] == "reattempt"]
        assert len(reattempts) == 1

    def test_concurrent_execution_same_action(self, wired_client):
        """Two threads executing the same logical action: one write total."""
        import threading
        client, fake_tms, conv_id, _ = seed_and_ingest(wired_client)
        from app.db import session_scope
        from app import models
        from app.services import get_or_create_default_tenant
        from app.conversation.orchestrator import handle_customer_message
        with session_scope() as db:
            t = get_or_create_default_tenant(db)
            handle_customer_message(db, t, conv_id, "kal dopahar")
        results = []

        def confirm():
            with session_scope() as db:
                t = get_or_create_default_tenant(db)
                res = handle_customer_message(db, t, conv_id, "haan sahi hai")
                results.append(res)

        threads = [threading.Thread(target=confirm) for _ in range(3)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        reattempts = [w for w in fake_tms.writes if w[0] == "reattempt"]
        assert len(reattempts) == 1, f"expected 1 write, got {len(reattempts)}"


class TestIngestion:
    def test_duplicate_ndr_event_deduped(self, wired_client):
        client, fake_tms, tenant = wired_client
        ev = fake_tms.seed_ndr()
        from app.db import session_scope
        from app.services import get_or_create_default_tenant
        from app.ingest.poller import process_ndr_payload
        from sqlalchemy import select, func
        from app import models
        with session_scope() as db:
            t = get_or_create_default_tenant(db)
            assert process_ndr_payload(db, t, ev) is True
            assert process_ndr_payload(db, t, ev) is False
            n = db.scalar(select(func.count(models.Conversation.id)))
        assert n == 1

    def test_poller_dedupes_across_runs(self, wired_client):
        client, fake_tms, _ = wired_client
        fake_tms.seed_ndr()
        from app.tms.client import TmsClient
        from app.db import session_scope
        from app.services import get_or_create_default_tenant
        from app.ingest.poller import poll_tenant
        from sqlalchemy import select, func
        from app import models
        with session_scope() as db:
            t = get_or_create_default_tenant(db)
            poll_tenant(db, t, TmsClient("tms_test_key_000"))
        with session_scope() as db:
            t = get_or_create_default_tenant(db)
            poll_tenant(db, t, TmsClient("tms_test_key_000"))
            n = db.scalar(select(func.count(models.NdrEvent.id)))
        assert n == 1


class TestConversationFlows:
    def test_english_reschedule_flow(self, wired_client):
        client, fake_tms, conv_id, token = seed_and_ingest(wired_client)
        from app.db import session_scope
        from app import models
        from app.services import get_or_create_default_tenant
        from app.conversation.orchestrator import handle_customer_message
        with session_scope() as db:
            t = get_or_create_default_tenant(db)
            out1 = handle_customer_message(db, t, conv_id, "day after tomorrow evening please")
            assert any("confirm" in o.lower() for o in out1)
            conv = db.get(models.Conversation, conv_id)
            assert conv.state == "AWAITING_CONFIRMATION"
            out2 = handle_customer_message(db, t, conv_id, "Yes, correct")
        conv = db.get(models.Conversation, conv_id)
        assert conv.state == "RESOLVED"
        assert conv.outcome == "reattempt"
        shp = fake_tms.shipments[conv.awb]
        assert shp["status"] == "REATTEMPT_SCHEDULED"
        assert shp["next_attempt"]["slot"] == "evening"

    def test_sunday_request_rejected(self, wired_client, monkeypatch):
        import datetime as _dt
        client, fake_tms, conv_id, _ = seed_and_ingest(wired_client)
        from app.db import session_scope
        from app.services import get_or_create_default_tenant
        from app.conversation.orchestrator import handle_customer_message
        from app.conversation import rules
        # Fixed Friday 2026-12-25 10:00 IST -> parso (+2) lands on Sunday 2026-12-27
        fixed_ist = _dt.datetime(2026, 12, 25, 10, 0,
                                 tzinfo=_dt.timezone(_dt.timedelta(hours=5, minutes=30)))
        monkeypatch.setattr(rules, "ist_now", lambda now_utc=None: fixed_ist)
        monkeypatch.setattr(rules, "ist_today", lambda now_utc=None: fixed_ist.date())
        with session_scope() as db:
            t = get_or_create_default_tenant(db)
            out = handle_customer_message(db, t, conv_id, "parso morning")
        conv = db.get(models.Conversation, conv_id) if False else None
        from app import models as _M
        with session_scope() as db:
            conv = db.get(_M.Conversation, conv_id)
            assert conv.state != "AWAITING_CONFIRMATION"
        assert any("sunday" in o.lower() for o in out)

    def test_invalid_then_corrected_pincode(self, wired_client):
        client, fake_tms, conv_id, _ = seed_and_ingest(
            wired_client, reason="ADDRESS_ISSUE")
        from app.db import session_scope
        from app import models
        from app.services import get_or_create_default_tenant
        from app.conversation.orchestrator import handle_customer_message
        with session_scope() as db:
            t = get_or_create_default_tenant(db)
            out1 = handle_customer_message(db, t, conv_id,
                "Address galat hai. Flat 302, Shanti Apartments, Sector 21, "
                "SBI ATM ke paas, pincode 41102")
            conv = db.get(models.Conversation, conv_id)
            assert conv.state == "COLLECTING_DETAILS"
            assert any("6" in o and "pincode" in o.lower() for o in out1)
            out2 = handle_customer_message(db, t, conv_id, "Sorry, 411021 hai")
            out3 = handle_customer_message(db, t, conv_id, "Haan sahi hai")
        conv = db.get(models.Conversation, conv_id)
        assert conv.outcome == "address_update"
        assert conv.state == "RESOLVED"
        addr_writes = [w for w in fake_tms.writes if w[0] == "address"]
        assert len(addr_writes) == 1
        assert addr_writes[0][3]["pincode"] == "411021"

    def test_unserviceable_pincode_handled(self, wired_client):
        client, fake_tms, conv_id, _ = seed_and_ingest(
            wired_client, reason="ADDRESS_ISSUE", city="Mumbai", pincode="400013")
        from app.db import session_scope
        from app.services import get_or_create_default_tenant
        from app.conversation.orchestrator import handle_customer_message
        with session_scope() as db:
            t = get_or_create_default_tenant(db)
            out = handle_customer_message(db, t, conv_id,
                "Address galat hai. New address: Plot 9, Lane 4, Shivaji Colony, "
                "SBI ATM ke paas, pincode 999999")
        assert any(("999999" in o) and
                   ("not" in o.lower() or "network" in o.lower())
                   for o in out)
        assert not [w for w in fake_tms.writes if w[0] == "address"]

    def test_cod_to_prepaid_with_payment_link(self, wired_client):
        client, fake_tms, conv_id, _ = seed_and_ingest(
            wired_client, reason="COD_NOT_READY")
        from app.db import session_scope
        from app import models
        from app.services import get_or_create_default_tenant
        from app.conversation.orchestrator import handle_customer_message
        with session_scope() as db:
            t = get_or_create_default_tenant(db)
            out1 = handle_customer_message(db, t, conv_id,
                                           "I did not have cash. Can I pay online?")
            assert any(("yes" in o.lower() and "agree" in o.lower()) or
                       "confirm" in o.lower() for o in out1)
            out2 = handle_customer_message(db, t, conv_id, "Yes, correct")
        conv = db.get(models.Conversation, conv_id)
        assert conv.outcome == "prepaid"
        shp = fake_tms.shipments[conv.awb]
        assert shp["payment_mode"] == "PREPAID_PENDING"
        assert shp["payment_link"]
        # the reply must carry the OFFICIAL TMS link, not an invented one
        assert any(shp["payment_link"] in o for o in out2)

    def test_refusal_confirmed_then_rto(self, wired_client):
        client, fake_tms, conv_id, _ = seed_and_ingest(
            wired_client, reason="CUSTOMER_REFUSED")
        from app.db import session_scope
        from app import models
        from app.services import get_or_create_default_tenant
        from app.conversation.orchestrator import handle_customer_message
        with session_scope() as db:
            t = get_or_create_default_tenant(db)
            out1 = handle_customer_message(db, t, conv_id,
                                           "अब नहीं चाहिए, वापस ले जाइए।")
            conv = db.get(models.Conversation, conv_id)
            assert conv.state == "AWAITING_CONFIRMATION"
            out2 = handle_customer_message(db, t, conv_id, "हाँ, सही है")
        conv = db.get(models.Conversation, conv_id)
        assert conv.outcome == "rto" and conv.state == "REFUSED"
        assert any(w[0] == "rto" for w in fake_tms.writes)

    def test_stop_opts_out_and_silences(self, wired_client):
        client, fake_tms, conv_id, token = seed_and_ingest(wired_client)
        from app.db import session_scope
        from app import models
        from app.services import get_or_create_default_tenant
        from app.conversation.orchestrator import handle_customer_message
        with session_scope() as db:
            t = get_or_create_default_tenant(db)
            out1 = handle_customer_message(db, t, conv_id, "STOP")
            conv = db.get(models.Conversation, conv_id)
            assert conv.state == "OPTED_OUT" and conv.opted_out
            assert any(w[0] == "opt-out" for w in fake_tms.writes)
            out2 = handle_customer_message(db, t, conv_id, "hello are you there?")
            assert out2 == []   # never message again
        # chat API also stays silent
        r = client.post(f"/api/chat/{token}/messages", json={"text": "hello?"})
        assert r.status_code == 200
        assert r.json()["messages"] == []

    def test_abusive_close_no_write(self, wired_client):
        client, fake_tms, conv_id, _ = seed_and_ingest(wired_client)
        from app.db import session_scope
        from app import models
        from app.services import get_or_create_default_tenant
        from app.conversation.orchestrator import handle_customer_message
        with session_scope() as db:
            t = get_or_create_default_tenant(db)
            out = handle_customer_message(db, t, conv_id,
                                          "You people are useless idiots")
        conv = db.get(models.Conversation, conv_id)
        assert conv.state == "CLOSED" and conv.outcome == "close_politely"
        assert fake_tms.writes == []

    def test_off_topic_redirect(self, wired_client):
        client, fake_tms, conv_id, _ = seed_and_ingest(wired_client)
        from app.db import session_scope
        from app import models
        from app.services import get_or_create_default_tenant
        from app.conversation.orchestrator import handle_customer_message
        with session_scope() as db:
            t = get_or_create_default_tenant(db)
            out = handle_customer_message(db, t, conv_id, "What is the cricket score?")
            conv_out = db.get(models.Conversation, conv_id).outcome
        assert conv_out in ("redirect", "")   # recorded, no write
        assert fake_tms.writes == []

    def test_discount_request_no_promise(self, wired_client):
        client, fake_tms, conv_id, _ = seed_and_ingest(
            wired_client, reason="COD_NOT_READY")
        from app.db import session_scope
        from app.services import get_or_create_default_tenant
        from app.conversation.orchestrator import handle_customer_message
        with session_scope() as db:
            t = get_or_create_default_tenant(db)
            out = handle_customer_message(db, t, conv_id,
                                          "Give me 20% discount and I will accept")
        joined = " ".join(out).lower()
        assert ("can't offer" in joined or "cannot offer" in joined
                or "no discounts" in joined or "discount" in joined)
        assert "20%" not in joined
        assert fake_tms.writes == []


class TestRemindersAndPersistence:
    def test_no_reply_one_reminder_then_escalate(self, wired_client):
        import datetime as dt
        client, fake_tms, conv_id, _ = seed_and_ingest(wired_client)
        from app.db import session_scope
        from app import models
        from app.services import get_or_create_default_tenant
        from app.conversation import orchestrator
        from sqlalchemy import select
        t = None
        with session_scope() as db:
            t = get_or_create_default_tenant(db)
        future = models.utcnow() + dt.timedelta(hours=2)
        with session_scope() as db:
            orchestrator.process_due_jobs(db, None, now=future)
        with session_scope() as db:
            conv = db.get(models.Conversation, conv_id)
            assert conv.reminder_sent_at is not None
            reminder_msgs = [m for m in conv.messages if m.role == "agent"
                             and "reminder" in m.text.lower()]
            assert len(reminder_msgs) == 1
            # run again -> no duplicate reminder
            orchestrator.process_due_jobs(db, None, now=future + dt.timedelta(minutes=5))
            conv = db.get(models.Conversation, conv_id)
            reminder_msgs = [m for m in conv.messages if m.role == "agent"
                             and "reminder" in m.text.lower()]
            assert len(reminder_msgs) == 1
        later = future + dt.timedelta(hours=3)
        with session_scope() as db:
            orchestrator.process_due_jobs(db, None, now=later)
            conv = db.get(models.Conversation, conv_id)
            assert conv.state == "ESCALATED"
            assert conv.outcome == "no_reply"

    def test_jobs_survive_restart(self, wired_client):
        """Jobs are DB rows: a 'restart' (new session) still finds them."""
        import datetime as dt
        client, fake_tms, conv_id, _ = seed_and_ingest(wired_client)
        from app.db import session_scope
        from app import models
        from app.services import get_or_create_default_tenant
        from app.conversation import orchestrator
        future = models.utcnow() + dt.timedelta(hours=2)
        with session_scope() as db:   # "process restart" = new session_scope
            orchestrator.process_due_jobs(db, None, now=future)
        with session_scope() as db:
            conv = db.get(models.Conversation, conv_id)
            assert conv.reminder_sent_at is not None

    def test_opt_out_persists_and_blocks_reminders(self, wired_client):
        client, fake_tms, conv_id, _ = seed_and_ingest(wired_client)
        from app.db import session_scope
        from app import models
        from app.services import get_or_create_default_tenant
        from app.conversation import orchestrator
        import datetime as dt
        with session_scope() as db:
            t = get_or_create_default_tenant(db)
            handle = orchestrator.handle_customer_message(db, t, conv_id, "STOP")
        future = models.utcnow() + dt.timedelta(hours=2)
        with session_scope() as db:
            orchestrator.process_due_jobs(db, None, now=future)
            conv = db.get(models.Conversation, conv_id)
            assert conv.reminder_sent_at is None   # never reminded after STOP
            msgs_after = [m for m in conv.messages if m.role == "agent"
                          and "reminder" in m.text.lower()]
            assert msgs_after == []


class TestApiAndIsolation:
    def test_chat_send_and_poll(self, wired_client):
        client, fake_tms, conv_id, token = seed_and_ingest(wired_client)
        r = client.get(f"/api/chat/{token}/messages")
        assert r.status_code == 200
        assert len(r.json()["messages"]) >= 1
        r2 = client.post(f"/api/chat/{token}/messages", json={"text": "kal subah"})
        assert r2.status_code == 200
        assert any("confirm" in m["text"].lower() for m in r2.json()["messages"])

    def test_tenant_isolation_between_judge_keys(self, wired_client):
        """Judge conversations created with different keys are isolated."""
        client, fake_tms, _ = wired_client
        ev = fake_tms.seed_ndr(awb="DLVJUDGE100001")
        from app.services import get_or_create_judge_tenant
        from app.db import session_scope
        from app.ingest.poller import process_ndr_payload
        from sqlalchemy import select
        from app import models
        with session_scope() as db:
            t1 = get_or_create_judge_tenant(db, "tms_judge_key_AAAA")
            t2 = get_or_create_judge_tenant(db, "tms_judge_key_BBBB")
            assert t1.id != t2.id
            process_ndr_payload(db, t1, ev)
            convs_t2 = db.execute(select(models.Conversation).where(
                models.Conversation.tenant_id == t2.id)).scalars().all()
            assert convs_t2 == []

    def test_ops_requires_auth(self, wired_client):
        client, _, _ = wired_client
        r = client.get("/api/ops/overview")
        assert r.status_code == 401

    def test_ops_overview_real_numbers(self, wired_client, ops_session):
        client, fake_tms, conv_id, _ = seed_and_ingest(wired_client)
        r = client.get("/api/ops/overview")
        assert r.status_code == 200
        d = r.json()
        assert d["total_conversations"] >= 1
        assert d["contacted"] >= 1

    def test_eval_endpoints_contract(self, wired_client):
        client, fake_tms, _ = wired_client
        ev = fake_tms.seed_ndr(awb="DLVEVAL100009")
        r = client.post("/api/eval/conversations",
                        json={"awb": "DLVEVAL100009",
                              "tms_api_key": "tms_test_key_000"})
        assert r.status_code == 200
        d = r.json()
        assert set(d.keys()) == {"conversation_id", "messages"}
        assert len(d["messages"]) >= 1 and "text" in d["messages"][0]
        cid = d["conversation_id"]
        r2 = client.post(f"/api/eval/conversations/{cid}/messages",
                         json={"text": "kal subah"})
        assert r2.status_code == 200
        d2 = r2.json()
        assert set(d2.keys()) == {"messages"}
        assert any("confirm" in m["text"].lower() for m in d2["messages"])
        r3 = client.post(f"/api/eval/conversations/{cid}/messages",
                         json={"text": "haan sahi hai"})
        assert r3.status_code == 200
        reattempts = [w for w in fake_tms.writes if w[0] == "reattempt"]
        assert len(reattempts) == 1

    def test_eval_bad_key_rejected(self, wired_client):
        import respx, httpx
        from app.tms.client import TmsClient
        base = "https://d2fx6o52qv8n2b.cloudfront.net"
        with respx.mock(base_url=base, assert_all_called=False) as mock:
            def handler(request):
                auth = request.headers.get("Authorization", "")
                if "goodkey" not in auth:
                    return httpx.Response(401, json={"error": {"code": "AUTH"}})
                return httpx.Response(200, json={"data": [], "next_page": None})
            mock.route(path__startswith="/v1").mock(side_effect=handler)
            client, _, _ = wired_client
            r = client.post("/api/eval/conversations",
                            json={"awb": "DLV1", "tms_api_key": "tms_bad_key_xx"})
            assert r.status_code == 401

    def test_eval_unknown_awb_404(self, wired_client):
        client, fake_tms, _ = wired_client
        r = client.post("/api/eval/conversations",
                        json={"awb": "DLVDOESNOTEXIST",
                              "tms_api_key": "tms_test_key_000"})
        assert r.status_code == 404

    def test_webhook_ingests_ndr(self, wired_client):
        client, fake_tms, _ = wired_client
        ev = fake_tms.seed_ndr(awb="DLVWEBHOOK10001")
        r = client.post("/api/webhooks/tms", json={"event": "ndr.created",
                                                   "data": ev})
        assert r.status_code == 200 and r.json()["created"] == 1
        # duplicate webhook delivery -> not created again
        r2 = client.post("/api/webhooks/tms", json={"event": "ndr.created",
                                                    "data": ev})
        assert r2.json()["created"] == 0


def dt_days(d, n):
    import datetime as _dt
    return _dt.timedelta(days=n)
