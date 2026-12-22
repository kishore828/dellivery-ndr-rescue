"""Comprehensive tests for Phases 1, 2, 3, and 5:
- Hybrid NLU (negations, corrections, conflicts, indirect opt-out, passed slots)
- LLM schema validation, fallback on timeout/500/429, usage & latency tracking
- PII masking & outgoing LLM HTTP payload interception
- STOP during human takeover, confirmation, pending, escalated, resolved, TMS failure
- Tenant-scoped opt-out blocking new NDRs & human manual messages
- Address landmark/city reconciliation, restart recovery, cross-worker rate limiting
"""
from __future__ import annotations

import datetime as dt
import json
import logging

import httpx
import pytest
import respx
from sqlalchemy import select

from app import models
from app.config import settings
from app.conversation import llm, nlu, orchestrator, rules, states
from app.db import session_scope
from app.ingest.poller import process_ndr_payload
from app.safety import masking
from app.services import get_or_create_default_tenant
from app.tms import actions
from app.tms.ratelimit import RateLimiterRegistry
from tests.integration.test_tms_and_flows import seed_and_ingest


# ============================================================ Phase 1: NLU/LLM

class TestPhase1Nlu:
    def test_three_reported_failures_fixed(self):
        r1 = nlu.analyze("Please do not cancel my order, I want it tomorrow evening")
        assert r1.intent == "reschedule"
        assert r1.day_offset == 1
        assert r1.slot == "evening"

        r2 = nlu.analyze("Stop messaging me")
        assert r2.intent == "opt_out" and r2.is_stop is True

        r3 = nlu.analyze("I do not want any more messages")
        assert r3.intent == "opt_out" and r3.is_stop is True

    def test_negation_and_corrections(self):
        assert nlu.analyze("cancel mat karo, kal subah bhejo").intent == "reschedule"
        r = nlu.analyze("रद्द मत कीजिए, परसों शाम को भेज दें")
        assert r.intent == "reschedule" and r.day_offset == 2 and r.slot == "evening"

        r_ta = nlu.analyze("ரத்து செய்ய வேண்டாம், நாளை மாலை வாருங்கள்")
        assert r_ta.intent == "reschedule" and r_ta.day_offset == 1 and r_ta.slot == "evening"

        # Correction of date, slot, and pincode
        assert rules.resolve_day_offset("not today, day after tomorrow") == 2
        assert rules.detect_slot("morning nahi, evening please") == "evening"
        r_pin = nlu.analyze("Address galat hai, pincode 41102 nahi 411021, Flat 10, MG Road")
        assert r_pin.intent == "address" and r_pin.pincode == "411021"

    def test_stop_false_positive_guards(self):
        addr = nlu.analyze("Address galat hai. Flat 4, near Bus Stop, pincode 560038")
        assert addr.intent == "address" and not addr.is_stop

        resch = nlu.analyze("Please do not stop my delivery, deliver tomorrow morning")
        assert resch.intent == "reschedule" and not resch.is_stop

    def test_slang_typos_and_tanglish(self):
        r1 = nlu.analyze("tmrw evng pls")
        assert r1.intent == "reschedule" and r1.day_offset == 1 and r1.slot == "evening"

        r2 = nlu.analyze("naliku maalai vaanga")
        assert r2.intent == "reschedule" and r2.day_offset == 1 and r2.slot == "evening"
        assert r2.language == "ta"

        r3 = nlu.analyze("order vendam")
        assert r3.intent == "refusal"

    def test_passed_slot_rejected_for_today(self, wired_client, monkeypatch):
        client, fake_tms, conv_id, _ = seed_and_ingest(wired_client)
        # 15:30 IST -> morning (cutoff 12:00) has passed, evening (cutoff 21:00) is open
        fixed_utc = dt.datetime(2026, 12, 22, 10, 0, tzinfo=dt.timezone.utc)  # Tue 15:30 IST
        monkeypatch.setattr(rules, "ist_now", lambda now_utc=None: fixed_utc.astimezone(
            dt.timezone(dt.timedelta(hours=5, minutes=30))))
        monkeypatch.setattr(rules, "ist_today", lambda now_utc=None: fixed_utc.astimezone(
            dt.timezone(dt.timedelta(hours=5, minutes=30))).date())

        with session_scope() as db:
            t = get_or_create_default_tenant(db)
            out1 = orchestrator.handle_customer_message(db, t, conv_id, "today morning")
            assert "passed" in out1[0].lower() or "nikal" in out1[0].lower()
            conv = db.get(models.Conversation, conv_id)
            assert conv.state == states.COLLECTING_DETAILS

            out2 = orchestrator.handle_customer_message(db, t, conv_id, "today evening")
            assert "confirm" in out2[0].lower()

    def test_conflicting_intent_asks_clarification_instead_of_rto(self, wired_client):
        client, fake_tms, conv_id, _ = seed_and_ingest(wired_client)
        with session_scope() as db:
            t = get_or_create_default_tenant(db)
            out = orchestrator.handle_customer_message(
                db, t, conv_id, "Deliver tomorrow or cancel it, I don't know"
            )
            conv = db.get(models.Conversation, conv_id)
            assert conv.state != states.REFUSED
            assert conv.state != states.AWAITING_CONFIRMATION
            assert fake_tms.writes == []
            assert len(out) == 1

    def test_hybrid_llm_invoked_on_conflict_and_records_usage_and_fallback(
        self, wired_client, monkeypatch
    ):
        client, fake_tms, conv_id, _ = seed_and_ingest(wired_client)
        monkeypatch.setattr(settings, "llm_provider", "groq")
        monkeypatch.setattr(settings, "llm_base_url", "https://llm.test/v1")
        monkeypatch.setattr(settings, "llm_api_key", "gsk_test_secret_123456")
        monkeypatch.setattr(settings, "llm_model", "qwen/qwen3.8-27b")
        llm.reset_provider_cache()

        captured = []
        with respx.mock(assert_all_called=False) as mock:
            def llm_handler(request):
                body = json.loads(request.content)
                captured.append(body)
                if len(captured) == 1:
                    return httpx.Response(200, json={
                        "choices": [{"message": {"content": json.dumps({
                            "intent": "reschedule",
                            "language": "en",
                            "confidence": "high",
                            "needs_clarification": False,
                            "day_offset": 1,
                            "slot": "evening",
                        })}}],
                        "usage": {"prompt_tokens": 120, "completion_tokens": 40},
                    })
                # Second call simulates 429 rate-limit -> graceful deterministic fallback
                return httpx.Response(429, json={"error": {"message": "rate limited"}})

            mock.post("https://llm.test/v1/chat/completions").mock(side_effect=llm_handler)

            with session_scope() as db:
                t = get_or_create_default_tenant(db)
                # Conflict/negation triggers LLM even though deterministic had a signal
                out = orchestrator.handle_customer_message(
                    db, t, conv_id, "maybe cancel or maybe tomorrow evening?"
                )
                assert len(captured) == 1
                assert "confirm" in out[0].lower()

                usages = db.execute(select(models.AiUsage)).scalars().all()
                assert len(usages) == 1
                assert usages[0].ok is True
                assert usages[0].prompt_tokens == 120
                assert usages[0].completion_tokens == 40
                assert usages[0].cost_usd > 0

                # Second ambiguous message hits 429 -> falls back without crashing
                out2 = orchestrator.handle_customer_message(
                    db, t, conv_id, "hmm unsure what to do"
                )
                assert len(out2) == 1
                usages2 = db.execute(select(models.AiUsage)).scalars().all()
                assert len(usages2) == 2 and usages2[1].ok is False
        llm.reset_provider_cache()


# ============================================================ Phase 2: Masking

class TestPhase2Masking:
    def test_full_pii_boundary_example(self):
        raw = ("My name is Ravi Kumar, Flat 408, Green Residency, "
               "near City Mall, Hyderabad 500081, phone 9876543210")
        masked = masking.mask_text_for_ai(
            raw, known_customer="Ravi Kumar", known_city="Hyderabad",
            known_address="Flat 408, Green Residency",
        )
        for leak in ("Ravi", "Kumar", "408", "Green Residency", "City Mall",
                     "Hyderabad", "500081", "9876543210", "98****"):
            assert leak not in masked, f"leaked {leak!r} in {masked!r}"
        assert "[NAME]" in masked
        assert "[PHONE]" in masked
        assert "[PINCODE]" in masked
        assert "[LANDMARK]" in masked

    def test_emails_upi_cards_and_ids_masked(self):
        raw = ("I am Priya Nair, email priya.nair@example.com, UPI priya@okicici, "
               "card 4111-2222-3333-4444, AWB DLV99887766, phone +91 98765-43210")
        masked = masking.mask_text_for_ai(raw)
        for leak in ("Priya", "Nair", "priya.nair@example.com", "priya@okicici",
                     "4111", "4444", "DLV99887766", "98765", "43210"):
            assert leak not in masked, f"leaked {leak!r} in {masked!r}"

    def test_outgoing_llm_http_payload_has_zero_pii(self, wired_client, monkeypatch, caplog):
        client, fake_tms, conv_id, _ = seed_and_ingest(
            wired_client,
            name="Ravi Kumar",
            phone="9876543210",
            city="Hyderabad",
            pincode="500081",
        )
        monkeypatch.setattr(settings, "llm_provider", "groq")
        monkeypatch.setattr(settings, "llm_base_url", "https://llm.test/v1")
        monkeypatch.setattr(settings, "llm_api_key", "gsk_super_secret_token_999")
        monkeypatch.setattr(settings, "llm_model", "qwen/qwen3.8-27b")
        llm.reset_provider_cache()

        outgoing_bodies: list[str] = []
        with respx.mock(assert_all_called=False) as mock:
            def capture(request):
                outgoing_bodies.append(request.content.decode("utf-8"))
                return httpx.Response(200, json={
                    "choices": [{"message": {"content": json.dumps({
                        "intent": "clarify", "confidence": "low",
                        "needs_clarification": True,
                    })}}],
                    "usage": {"prompt_tokens": 50, "completion_tokens": 20},
                })

            mock.post("https://llm.test/v1/chat/completions").mock(side_effect=capture)
            caplog.set_level(logging.INFO)
            with session_scope() as db:
                t = get_or_create_default_tenant(db)
                orchestrator.handle_customer_message(
                    db, t, conv_id,
                    "Please check: My name is Ravi Kumar, Flat 408, Green Residency, "
                    "near City Mall, Hyderabad 500081, email ravi@example.com, "
                    "UPI ravi@okicici, phone 9876543210 — wait should I reschedule or cancel?",
                )

        assert len(outgoing_bodies) == 1
        sent = outgoing_bodies[0]
        for secret_or_pii in (
            "Ravi", "Kumar", "408", "Green Residency", "City Mall",
            "Hyderabad", "500081", "9876543210", "ravi@example.com",
            "ravi@okicici", "gsk_super_secret_token_999", "tms_test_key_000",
        ):
            assert secret_or_pii not in sent, f"PII/secret {secret_or_pii!r} sent to LLM!"
            assert secret_or_pii not in caplog.text, f"PII/secret {secret_or_pii!r} in logs!"
        llm.reset_provider_cache()

    def test_unreliable_masking_skips_external_llm(self, wired_client, monkeypatch):
        client, fake_tms, conv_id, _ = seed_and_ingest(wired_client)
        monkeypatch.setattr(settings, "llm_provider", "groq")
        monkeypatch.setattr(settings, "llm_base_url", "https://llm.test/v1")
        monkeypatch.setattr(settings, "llm_api_key", "gsk_test_123456")
        llm.reset_provider_cache()

        called = {"n": 0}
        with respx.mock(assert_all_called=False) as mock:
            def _boom(request):
                called["n"] += 1
                return httpx.Response(200, json={})
            mock.post("https://llm.test/v1/chat/completions").mock(side_effect=_boom)
            # Raw unmasked address-context digits that cannot be safely masked
            monkeypatch.setattr(
                masking, "mask_for_ai_with_check",
                lambda *a, **kw: ("raw unsafe 9876543210", False),
            )
            with session_scope() as db:
                t = get_or_create_default_tenant(db)
                out = orchestrator.handle_customer_message(
                    db, t, conv_id, "confusing text 9876543210"
                )
        assert called["n"] == 0
        assert len(out) == 1
        llm.reset_provider_cache()


# ============================================================ Phase 3: STOP

class TestPhase3StopAndOptOut:
    @pytest.mark.parametrize("stop_phrase", [
        "STOP",
        "Stop messaging me",
        "I do not want any more messages",
    ])
    def test_stop_during_human_takeover(self, wired_client, ops_session, stop_phrase):
        client, fake_tms, conv_id, _ = seed_and_ingest(wired_client)
        r = client.post(f"/api/ops/conversations/{conv_id}/takeover")
        assert r.status_code == 200

        with session_scope() as db:
            t = get_or_create_default_tenant(db)
            conv = db.get(models.Conversation, conv_id)
            assert conv.state == states.HUMAN_TAKEOVER

            out = orchestrator.handle_customer_message(db, t, conv_id, stop_phrase)
            assert len(out) == 1
            conv = db.get(models.Conversation, conv_id)
            assert conv.state == states.OPTED_OUT
            assert conv.opted_out is True
            assert conv.human_takeover is False
            assert any(w[0] == "opt-out" for w in fake_tms.writes)

            # Human manual messaging must now be blocked
            r_man = client.post(
                f"/api/ops/conversations/{conv_id}/manual",
                json={"text": "Hello sir"},
            )
            assert r_man.status_code == 400

    def test_stop_during_confirmation_and_resolved_and_escalated(self, wired_client):
        client, fake_tms, conv1, _ = seed_and_ingest(wired_client, awb="DLVSTOP00001")
        with session_scope() as db:
            t = get_or_create_default_tenant(db)
            orchestrator.handle_customer_message(db, t, conv1, "kal subah")
            assert db.get(models.Conversation, conv1).state == states.AWAITING_CONFIRMATION
            orchestrator.handle_customer_message(db, t, conv1, "Stop messaging me")
            assert db.get(models.Conversation, conv1).state == states.OPTED_OUT

        # STOP after RESOLVED
        _, _, conv2, _ = seed_and_ingest(wired_client, awb="DLVSTOP00002", phone="9111122222")
        with session_scope() as db:
            t = get_or_create_default_tenant(db)
            orchestrator.handle_customer_message(db, t, conv2, "kal subah")
            orchestrator.handle_customer_message(db, t, conv2, "yes")
            assert db.get(models.Conversation, conv2).state == states.RESOLVED
            orchestrator.handle_customer_message(db, t, conv2, "I do not want any more messages")
            assert db.get(models.Conversation, conv2).state == states.OPTED_OUT

        # STOP after ESCALATED
        _, _, conv3, _ = seed_and_ingest(wired_client, awb="DLVSTOP00003", phone="9111133333")
        with session_scope() as db:
            t = get_or_create_default_tenant(db)
            future = models.utcnow() + dt.timedelta(hours=3)
            orchestrator.process_due_jobs(db, None, now=future)
            orchestrator.process_due_jobs(db, None, now=future + dt.timedelta(minutes=5))
            assert db.get(models.Conversation, conv3).state == states.ESCALATED
            orchestrator.handle_customer_message(db, t, conv3, "STOP")
            assert db.get(models.Conversation, conv3).state == states.OPTED_OUT

    def test_stop_tms_failure_still_persists_opt_out_and_blocks_new_ndrs(
        self, wired_client, monkeypatch
    ):
        import time as _time
        monkeypatch.setattr(_time, "sleep", lambda _s: None)
        client, fake_tms, conv_id, _ = seed_and_ingest(
            wired_client, awb="DLVSTOPFAIL1", phone="9888877777"
        )
        fake_tms.fail_next = 20  # force TMS opt-out to fail completely
        with session_scope() as db:
            t = get_or_create_default_tenant(db)
            out = orchestrator.handle_customer_message(db, t, conv_id, "Stop messaging me")
            assert len(out) == 1
            conv = db.get(models.Conversation, conv_id)
            assert conv.opted_out is True
            assert conv.state == states.OPTED_OUT
            jobs = db.execute(select(models.ReminderJob).where(
                models.ReminderJob.conversation_id == conv_id)).scalars().all()
            assert all(j.status != "pending" for j in jobs)

            # Subsequent customer message gets zero replies
            assert orchestrator.handle_customer_message(db, t, conv_id, "hello?") == []

        # New NDR for the SAME phone number in the same tenant must be suppressed
        fake_tms.fail_next = 0
        ev2 = fake_tms.seed_ndr(awb="DLVSTOPFAIL2", phone="9888877777")
        with session_scope() as db:
            t = get_or_create_default_tenant(db)
            process_ndr_payload(db, t, ev2)
            conv_new = db.execute(select(models.Conversation).where(
                models.Conversation.awb == "DLVSTOPFAIL2")).scalar_one()
            assert conv_new.opted_out is True
            assert conv_new.state == states.OPTED_OUT
            assert conv_new.messages == []


# ============================================================ Phase 5: TMS

class TestPhase5Reliability:
    def test_address_reconcile_checks_landmark_and_city(self, fake_tms):
        fake_tms.seed_ndr(awb="DLVADDRREC1", city="Mumbai", pincode="400013")
        fake_tms.update_address("DLVADDRREC1", "Flat 10, MG Road", "Old Mall",
                                "Mumbai", "560038", "k1")
        # line1 and pincode match, but landmark differs -> must NOT reconcile True
        assert not actions._reconcile(
            fake_tms, "DLVADDRREC1", "address",
            {"line1": "Flat 10, MG Road", "landmark": "New Temple",
             "city": "Mumbai", "pincode": "560038"}, {},
        )
        assert actions._reconcile(
            fake_tms, "DLVADDRREC1", "address",
            {"line1": "Flat 10, MG Road", "landmark": "Old Mall",
             "city": "Mumbai", "pincode": "560038"}, {},
        )

    def test_restart_recovery_reconciles_uncertain_action_without_rewrite(self, wired_client):
        client, fake_tms, conv_id, _ = seed_and_ingest(wired_client, awb="DLVRESTART1")
        payload = {"date": "2026-12-23", "slot": "evening", "note": "test"}
        # Simulate TMS already persisted the write, while local DB crashed as uncertain
        key = actions.idempotency_key_for(
            get_or_create_default_tenant(Session := None) if False else "",
            "DLVRESTART1", "reattempt", payload,
        )
        with session_scope() as db:
            t = get_or_create_default_tenant(db)
            conv = db.get(models.Conversation, conv_id)
            shp = db.get(models.Shipment, conv.shipment_id)
            key = actions.idempotency_key_for(t.id, shp.awb, "reattempt", payload)
            fake_tms.reattempt(shp.awb, payload["date"], payload["slot"], "test", key)
            writes_before = len(fake_tms.writes)

            db.add(models.ActionExecution(
                id=models.new_id("act"), tenant_id=t.id,
                conversation_id=conv.id, shipment_id=shp.id, awb=shp.awb,
                action_type="reattempt", payload=payload,
                idempotency_key=key, status="uncertain", attempts=6,
            ))
            db.commit()

            from app.services import get_tenant_client
            fixed = actions.reconcile_pending_actions(db, t.id, get_tenant_client(db, t))
            assert fixed == 1
            assert len(fake_tms.writes) == writes_before  # read-only reconcile, zero extra POST!
            act = db.execute(select(models.ActionExecution).where(
                models.ActionExecution.idempotency_key == key)).scalar_one()
            assert act.status == "succeeded"

    def test_cross_worker_rate_limiter_enforces_shared_quota(self, tmp_path):
        state_file = str(tmp_path / "rl_shared.json")
        worker_a = RateLimiterRegistry(max_per_minute=4, state_path=state_file, cross_worker=True)
        worker_b = RateLimiterRegistry(max_per_minute=4, state_path=state_file, cross_worker=True)

        worker_a.acquire("kid1", block=False)
        worker_b.acquire("kid1", block=False)
        worker_a.acquire("kid1", block=False)
        worker_b.acquire("kid1", block=False)
        with pytest.raises(TimeoutError):
            worker_a.acquire("kid1", block=False)
        assert worker_b.snapshot("kid1") == 4


class TestPhase7And8ConfigOps:
    def test_production_config_rejects_weak_secrets(self, monkeypatch):
        from app.config import load_settings
        monkeypatch.setenv("ENVIRONMENT", "production")
        monkeypatch.setenv("APP_SECRET", "change-me-to-a-long-random-string")
        monkeypatch.setenv("ADMIN_PASSWORD", "demo-admin")
        with pytest.raises(RuntimeError):
            load_settings()

        monkeypatch.setenv("APP_SECRET", "a" * 64)
        with pytest.raises(RuntimeError):
            load_settings()

        monkeypatch.setenv("ADMIN_PASSWORD", "strong-unique-prod-pw-2026")
        s = load_settings()
        assert s.admin_password == "strong-unique-prod-pw-2026"

    def test_ops_session_endpoint_and_brand_allowed_actions(self, wired_client):
        client, fake_tms, conv_id, _ = seed_and_ingest(wired_client, brand="Wakefit")
        r = client.get("/api/ops/session")
        assert r.status_code == 200 and r.json()["authenticated"] is False

        client.post("/api/ops/login", json={"username": "admin", "password": "test-admin"})
        r2 = client.get("/api/ops/session")
        assert r2.status_code == 200 and r2.json()["authenticated"] is True

        # Restrict Wakefit to address,opt_out only (disallow reattempt)
        with session_scope() as db:
            t = get_or_create_default_tenant(db)
            b = db.execute(select(models.Brand).where(
                models.Brand.tenant_id == t.id, models.Brand.name == "Wakefit"
            )).scalar_one()
            b.allowed_actions = "address,opt_out"
            db.commit()

        with session_scope() as db:
            t = get_or_create_default_tenant(db)
            orchestrator.handle_customer_message(db, t, conv_id, "kal subah")
            out = orchestrator.handle_customer_message(db, t, conv_id, "yes")
            assert not any(w[0] == "reattempt" for w in fake_tms.writes)
            assert len(out) == 1


class TestFinalHardeningRegressions:
    def test_database_url_normalization_preserves_credentials_and_ssl(self):
        from app.config import normalize_database_url
        u1 = "postgres://u_1:p%40ss%23word@db.host.internal:5432/ndr_db?sslmode=require"
        assert normalize_database_url(u1) == (
            "postgresql+psycopg://u_1:p%40ss%23word@db.host.internal:5432/ndr_db?sslmode=require"
        )
        u2 = "postgresql://user:pass@localhost:5432/mydb?sslmode=verify-full"
        assert normalize_database_url(u2) == (
            "postgresql+psycopg://user:pass@localhost:5432/mydb?sslmode=verify-full"
        )
        u3 = "postgresql+psycopg2://user:pass@localhost/mydb"
        assert normalize_database_url(u3) == "postgresql+psycopg://user:pass@localhost/mydb"
        u4 = "postgresql+psycopg://user:pass@localhost/mydb"
        assert normalize_database_url(u4) == u4
        u5 = "sqlite:///./ndr_rescue.db"
        assert normalize_database_url(u5) == u5

    def test_unfamiliar_street_city_address_masked_and_absent_from_llm(
        self, wired_client, monkeypatch, caplog
    ):
        raw_msg = "Can you come to 17 Rosewood Crescent, Srikakulam tomorrow?"
        masked, safe = masking.mask_for_ai_with_check(raw_msg)
        for leak in ("17", "Rosewood", "Crescent", "Srikakulam"):
            assert leak not in masked, f"leaked {leak!r} in {masked!r}"
        assert "[ADDRESS]" in masked and "[CITY]" in masked

        # Also ensure conservative fallback skips external LLM if unknown proper nouns/digits remain
        unsafe_masked, unsafe_ok = masking.mask_for_ai_with_check(
            "Deliver at unknown 99 foo bar baz"
        )
        assert unsafe_ok is False

        # Intercept outgoing HTTP call when LLM runs on a sanitized message
        client, fake_tms, conv_id, _ = seed_and_ingest(wired_client)
        monkeypatch.setattr(settings, "llm_provider", "groq")
        monkeypatch.setattr(settings, "llm_base_url", "https://llm.test/v1")
        monkeypatch.setattr(settings, "llm_api_key", "gsk_secret_test_key_000")
        llm.reset_provider_cache()

        sent_payloads = []
        with respx.mock(assert_all_called=False) as mock:
            def cap(request):
                sent_payloads.append(request.content.decode("utf-8"))
                return httpx.Response(200, json={
                    "choices": [{"message": {"content": json.dumps({
                        "intent": "reschedule", "confidence": "high",
                        "day_offset": 1, "slot": "morning",
                    })}}],
                    "usage": {"prompt_tokens": 40, "completion_tokens": 15},
                })
            mock.post("https://llm.test/v1/chat/completions").mock(side_effect=cap)
            caplog.set_level(logging.INFO)
            with session_scope() as db:
                t = get_or_create_default_tenant(db)
                orchestrator.handle_customer_message(
                    db, t, conv_id,
                    "Can you come to 17 Rosewood Crescent, Srikakulam tomorrow or cancel?",
                )
        assert len(sent_payloads) == 1
        for leak in ("17", "Rosewood", "Crescent", "Srikakulam", "gsk_secret_test_key_000"):
            assert leak not in sent_payloads[0]
            assert leak not in caplog.text
        llm.reset_provider_cache()

    @pytest.mark.parametrize("phrase", [
        "I want to stop receiving messages",
        "Stop receiving messages",
        "Don't contact me again",
        "Remove my number",
        "Unsubscribe me",
        "No further communication",
        "मुझे अब कोई मैसेज नहीं चाहिए",
        "mujhe aur msg nahi chahiye",
        "இனிமேல் எந்த செய்தியும் வேண்டாம்",
    ])
    def test_generalized_opt_out_without_llm(self, wired_client, phrase):
        client, fake_tms, conv_id, _ = seed_and_ingest(
            wired_client, awb=f"DLVOP{abs(hash(phrase)) % 100000:05d}"
        )
        with session_scope() as db:
            t = get_or_create_default_tenant(db)
            out1 = orchestrator.handle_customer_message(db, t, conv_id, phrase)
            assert len(out1) == 1
            conv = db.get(models.Conversation, conv_id)
            assert conv.opted_out is True and conv.state == states.OPTED_OUT
            assert orchestrator.handle_customer_message(db, t, conv_id, "hello?") == []

    def test_hold033_date_correction_across_weekdays_with_injected_clock(
        self, wired_client, monkeypatch
    ):
        # Test "रविवार दोपहर भेजिए" -> "अच्छा परसों भेज दें" (slot preserved!) -> "हाँ"
        # across Mon (0), Thu (3), Fri (4), Sat (5)
        ist_tz = dt.timezone(dt.timedelta(hours=5, minutes=30))
        # Base Monday 2026-12-21
        for offset_days, expect_resolved in [(0, True), (3, True), (4, False), (5, True)]:
            now_ist = dt.datetime(2026, 12, 21 + offset_days, 10, 0, tzinfo=ist_tz)
            monkeypatch.setattr(rules, "ist_now", lambda now_utc=None, _n=now_ist: _n)
            monkeypatch.setattr(rules, "ist_today", lambda now_utc=None, _n=now_ist: _n.date())
            client, fake_tms, conv_id, _ = seed_and_ingest(
                wired_client, awb=f"DLVWD{offset_days:05d}", lang="hi"
            )
            with session_scope() as db:
                t = get_or_create_default_tenant(db)
                out1 = orchestrator.handle_customer_message(db, t, conv_id, "रविवार दोपहर भेजिए")
                assert "रविवार" in out1[0]
                out2 = orchestrator.handle_customer_message(db, t, conv_id, "अच्छा परसों भेज दें")
                conv = db.get(models.Conversation, conv_id)
                if expect_resolved:
                    assert conv.state == states.AWAITING_CONFIRMATION
                    assert conv.pending_action.get("slot") == "afternoon"
                    orchestrator.handle_customer_message(db, t, conv_id, "हाँ")
                    conv = db.get(models.Conversation, conv_id)
                    assert conv.state == states.RESOLVED and conv.outcome == "reattempt"
                else:
                    # Friday + 2 = Sunday -> must remain rejected
                    assert conv.state == states.COLLECTING_DETAILS
                    assert "रविवार" in out2[0]

    def test_dashboard_metrics_pending_never_exceeds_total_ndrs(self, wired_client):
        from app.ops import analytics
        client, fake_tms, conv_id, _ = seed_and_ingest(wired_client, awb="DLVMETRIC1")
        with session_scope() as db:
            t = get_or_create_default_tenant(db)
            shp = db.execute(select(models.Shipment).where(
                models.Shipment.awb == "DLVMETRIC1")).scalar_one()
            # Even if a duplicate conversation row were present for the same shipment
            db.add(models.Conversation(
                id=models.new_id("cnv"), tenant_id=t.id, shipment_id=shp.id,
                awb=shp.awb, brand=shp.brand, reason_code="CUSTOMER_NOT_REACHABLE",
                state=states.AWAITING_CUSTOMER, chat_token=models.new_id("tok"),
            ))
            db.commit()
            ov = analytics.overview(db, t.id)
            assert ov["pending"] <= ov["total_ndrs"]
            assert ov["contacted"] <= ov["total_ndrs"]

    def test_favicon_returns_200(self, wired_client):
        client, _, _ = wired_client
        r = client.get("/favicon.ico")
        assert r.status_code == 200
        assert r.headers["content-type"].startswith("image/")
        assert len(r.content) > 0

    def test_reminders_pending_actions_and_optouts_survive_restart(self, tmp_path):
        from sqlalchemy import create_engine as _ce
        from sqlalchemy.orm import sessionmaker as _sm
        from app import db as db_mod
        from app.tms.actions import idempotency_key_for, reconcile_pending_actions

        db_path = tmp_path / "restart_persist.db"
        db_url = f"sqlite:///{db_path}"

        # Boot 1: write a due reminder, an uncertain pending action, and an OptOut conversation
        eng1 = _ce(db_url)
        db_mod.Base.metadata.create_all(eng1)
        S1 = _sm(bind=eng1, autoflush=False, expire_on_commit=False)
        with S1() as s:
            t = models.Tenant(
                id="t_rst", name="RestartBrand", tms_key_hash="h_rst", tms_api_key_enc="enc_rst"
            )
            s.add(t)
            shp1 = models.Shipment(
                id="shp_r1", tenant_id="t_rst", awb="AWBRST1", brand="Wakefit",
                status="NDR", customer_name="Asha", customer_phone="9876543210",
                preferred_language="en", cod_amount=500,
            )
            shp2 = models.Shipment(
                id="shp_r2", tenant_id="t_rst", awb="AWBRST2", brand="Wakefit",
                status="OPTED_OUT", customer_name="Bala", customer_phone="9876543211",
                preferred_language="en", cod_amount=400, opted_out=True,
            )
            s.add_all([shp1, shp2])
            s.flush()
            c1 = models.Conversation(
                id="cnv_r1", tenant_id="t_rst", shipment_id="shp_r1", awb="AWBRST1",
                brand="Wakefit", reason_code="CUSTOMER_NOT_REACHABLE", language="en",
                state=states.AWAITING_CUSTOMER, chat_token="tok_r1",
            )
            c2 = models.Conversation(
                id="cnv_r2", tenant_id="t_rst", shipment_id="shp_r2", awb="AWBRST2",
                brand="Wakefit", reason_code="CUSTOMER_NOT_REACHABLE", language="en",
                state=states.OPTED_OUT, opted_out=True, chat_token="tok_r2",
            )
            s.add_all([c1, c2])
            s.flush()
            past_due = dt.datetime.now(dt.timezone.utc).replace(tzinfo=None) - dt.timedelta(minutes=5)
            s.add(models.ReminderJob(
                conversation_id="cnv_r1", tenant_id="t_rst", kind="reminder",
                run_at=past_due, status="pending",
            ))
            s.add(models.OptOut(
                tenant_id="t_rst", phone_hash=masking.hash_phone("9876543211"), awb="AWBRST2"
            ))
            payload = {"date": "2026-12-23", "slot": "morning"}
            s.add(models.ActionExecution(
                id="act_r1", tenant_id="t_rst", conversation_id="cnv_r1",
                shipment_id="shp_r1", awb="AWBRST1", action_type="reattempt",
                idempotency_key=idempotency_key_for("t_rst", "AWBRST1", "reattempt", payload),
                payload=payload, status="uncertain", attempts=1,
            ))
            s.commit()
        eng1.dispose()

        # Boot 2: fresh SQLAlchemy engine (simulating full worker restart)
        eng2 = _ce(db_url)
        S2 = _sm(bind=eng2, autoflush=False, expire_on_commit=False)

        class _FakeRestartClient:
            def get_shipment(self, awb):
                return {"status": "REATTEMPT_SCHEDULED", "next_attempt": {"date": "2026-12-23", "slot": "morning"}}

        with S2() as s:
            t2 = s.get(models.Tenant, "t_rst")
            # 1) Due reminder survives and runs
            orchestrator.process_due_jobs(s, _FakeRestartClient())
            job = s.execute(select(models.ReminderJob).where(
                models.ReminderJob.conversation_id == "cnv_r1",
                models.ReminderJob.kind == "reminder",
            )).scalar_one()
            assert job.status != "pending"

            # 2) Uncertain action survives and reconciles cleanly
            n_rec = reconcile_pending_actions(s, "t_rst", _FakeRestartClient())
            assert n_rec == 1
            act = s.execute(select(models.ActionExecution).where(
                models.ActionExecution.awb == "AWBRST1")).scalar_one()
            assert act.status == "succeeded"

            # 3) Opt-out survives and blocks future messages
            assert orchestrator.handle_customer_message(s, t2, "cnv_r2", "hi there") == []
            assert s.get(models.Conversation, "cnv_r2").opted_out is True
        eng2.dispose()

    def test_evaluator_demo_dashboard_isolated_from_production(self, wired_client):
        client, _, prod_conv_id, _ = seed_and_ingest(wired_client, awb="DLVPROD999", brand="Wakefit")
        with session_scope() as db:
            t_prod = get_or_create_default_tenant(db)
            prod_brand = db.execute(select(models.Brand).where(
                models.Brand.tenant_id == t_prod.id, models.Brand.name == "Wakefit"
            )).scalar_one()
            prod_brand_id = prod_brand.id
            prod_tone_before = prod_brand.tone

        # Evaluator opens Demo Dashboard without any admin credentials
        r = client.post("/api/ops/demo-login")
        assert r.status_code == 200 and r.json()["demo_mode"] is True

        sess = client.get("/api/ops/session").json()
        assert sess["authenticated"] is True and sess["demo_mode"] is True

        ov = client.get("/api/ops/overview").json()
        assert ov["demo_mode"] is True and ov["total_ndrs"] >= 10

        # Search & filter synthetic shipments (never includes production AWB)
        all_sh = client.get("/api/ops/shipments").json()
        assert all_sh["total"] >= 10
        assert all("DLVPROD999" != item["awb"] for item in all_sh["items"])
        flt = client.get("/api/ops/shipments?query=AWBDEMO0001&language=en&brand=Wakefit").json()
        assert flt["total"] == 1
        demo_conv_id = flt["items"][0]["conversation_id"]

        # Timeline, takeover, manual messaging, release, analytics, brand config work on demo tenant
        detail = client.get(f"/api/ops/conversations/{demo_conv_id}").json()
        assert len(detail["timeline"]) >= 2
        assert client.post(f"/api/ops/conversations/{demo_conv_id}/takeover").status_code == 200
        assert client.post(f"/api/ops/conversations/{demo_conv_id}/manual",
                           json={"text": "Demo operator reply"}).status_code == 200
        assert client.post(f"/api/ops/conversations/{demo_conv_id}/release").status_code == 200
        assert client.get("/api/ops/analytics").status_code == 200

        demo_brands = client.get("/api/ops/brands").json()
        assert demo_brands["demo_mode"] is True and len(demo_brands["items"]) == 10
        demo_brand_id = demo_brands["items"][0]["id"]
        upd = client.put(f"/api/ops/brands/{demo_brand_id}", json={"tone": "formal"})
        assert upd.status_code == 200 and upd.json()["brand"]["tone"] == "formal"

        # Strict isolation: demo session CANNOT access production conversation or edit production brands
        assert client.get(f"/api/ops/conversations/{prod_conv_id}").status_code == 403
        assert client.post(f"/api/ops/conversations/{prod_conv_id}/takeover").status_code == 403
        assert client.post(f"/api/ops/conversations/{prod_conv_id}/release").status_code == 403
        assert client.post(f"/api/ops/conversations/{prod_conv_id}/manual",
                           json={"text": "blocked"}).status_code == 403
        assert client.put(f"/api/ops/brands/{prod_brand_id}", json={"tone": "formal"}).status_code == 404

        with session_scope() as db:
            assert db.get(models.Brand, prod_brand_id).tone == prod_tone_before




