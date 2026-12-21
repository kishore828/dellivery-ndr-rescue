"""Conversation orchestrator: state machine, business rules, action execution.

Hybrid architecture:
- Deterministic logic owns safety constraints, STOP/opt-out persistence,
  business rules (IST dates, Sundays, slots, 6-digit pincode + serviceability),
  explicit confirmation requirements, brand allowed_actions, TMS writes, and
  idempotency.
- Configurable LLM refines intent/entities for unseen, negated, conflicting, or
  ambiguous messages (never seeing raw PII and never executing actions directly).
"""
from __future__ import annotations

import datetime as dt
import logging
import threading

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from .. import models
from ..config import settings
from ..safety import masking
from ..tms.actions import (
    ActionError, add_timeline, execute_action, idempotency_key_for,
)
from ..tms.client import TmsClient
from . import nlu, replies, rules, states
from .llm import get_provider

log = logging.getLogger("conversation.orchestrator")

# per-conversation in-process locks: customer messages / ops actions are
# serialized so repeated or concurrent sends can't double-execute actions.
_conv_locks: dict[str, threading.Lock] = {}
_locks_guard = threading.Lock()
_open_locks: dict[str, threading.Lock] = {}
_open_guard = threading.Lock()


def conv_lock(conv_id: str) -> threading.Lock:
    with _locks_guard:
        lk = _conv_locks.get(conv_id)
        if lk is None:
            lk = threading.Lock()
            _conv_locks[conv_id] = lk
        return lk


def _awb_open_lock(tenant_id: str, awb: str) -> threading.Lock:
    k = f"{tenant_id}|{awb}"
    with _open_guard:
        lk = _open_locks.get(k)
        if lk is None:
            lk = threading.Lock()
            _open_locks[k] = lk
        return lk


# --------------------------------------------------------------- data helpers

def _add_msg(db: Session, conv: models.Conversation, role: str, text: str,
             meta: dict | None = None) -> models.Message:
    seq = (db.execute(
        select(models.Message.seq).where(
            models.Message.conversation_id == conv.id)
        .order_by(models.Message.seq.desc()).limit(1)).scalar() or 0) + 1
    m = models.Message(conversation_id=conv.id, seq=seq, role=role, text=text,
                       language=conv.language, meta=meta or {})
    db.add(m)
    return m


def _tl(db: Session, conv: models.Conversation, event: str, detail: str,
        data: dict | None = None):
    add_timeline(db, conv.tenant_id, conv.shipment_id, conv.id, event, detail,
                 data or {})


def _set_state(db: Session, conv: models.Conversation, new_state: str):
    if not states.can_transition(conv.state, new_state):
        log.warning("illegal transition %s -> %s conv=%s", conv.state, new_state,
                    conv.id[:12])
        return
    conv.state = new_state


def shipment_of(db: Session, conv: models.Conversation) -> models.Shipment:
    return db.get(models.Shipment, conv.shipment_id)


_SANDBOX_SYNTHETIC_PHONE = "9167021521"


def is_opted_out_in_tenant(
    db: Session, tenant_id: str, awb: str = "", phone: str = ""
) -> bool:
    """Check stored opt-out registry within tenant scope by AWB or hashed phone.

    Note: The TMS sandbox's /v1/sandbox/ndr generator assigns a single hardcoded
    dummy phone ('9167021521') to unrelated synthetic customers, so cross-AWB
    phone matching is skipped for that placeholder while per-AWB opt-out is
    always enforced.
    """
    clauses = []
    if awb:
        clauses.append(models.OptOut.awb == awb)
    norm_phone = "".join(ch for ch in (phone or "") if ch.isdigit())
    if norm_phone and not norm_phone.endswith(_SANDBOX_SYNTHETIC_PHONE):
        clauses.append(models.OptOut.phone_hash == masking.hash_phone(phone))
    if not clauses:
        return False
    hit = db.execute(
        select(models.OptOut.id).where(
            models.OptOut.tenant_id == tenant_id,
            or_(*clauses),
        ).limit(1)
    ).scalar_one_or_none()
    return hit is not None


def _record_opt_out(db: Session, tenant_id: str, awb: str, phone: str):
    """Idempotently persist opt-out record (hashed phone only, never raw)."""
    existing = db.execute(
        select(models.OptOut).where(
            models.OptOut.tenant_id == tenant_id,
            models.OptOut.awb == awb,
        )
    ).scalar_one_or_none()
    ph = masking.hash_phone(phone or awb)
    if existing is None:
        db.add(models.OptOut(tenant_id=tenant_id, awb=awb, phone_hash=ph))
    elif phone and existing.phone_hash != ph:
        existing.phone_hash = ph


def _cancel_pending_jobs(db: Session, conv_id: str):
    for job in db.execute(select(models.ReminderJob).where(
        models.ReminderJob.conversation_id == conv_id,
        models.ReminderJob.status == "pending",
    )).scalars():
        job.status = "cancelled"


# ------------------------------------------------------------------ opening

def _brand_client(db: Session, tenant: models.Tenant) -> TmsClient | None:
    from ..services import get_tenant_client
    return get_tenant_client(db, tenant)


def _opening_text(db: Session, tenant: models.Tenant, shipment: models.Shipment,
                  conv: models.Conversation, reason: str) -> str:
    lang = conv.language or "en"
    kw = {"brand": shipment.brand or "Dellivery",
          "awb4": shipment.awb[-4:], "cod": int(shipment.cod_amount or 0)}
    if reason in replies.T["opening"]:
        text = replies.get("opening", lang, reason=reason, **kw)
        if not shipment.preferred_language:
            text += ("\n\nYou can reply in English, हिंदी, Hinglish or தமிழ் — "
                     "whichever you prefer.")
        return text
    return replies.get("opening_generic", lang,
                       brand=kw["brand"], awb4=kw["awb4"],
                       context=replies.context_for(reason, lang, brand=kw["brand"]))


def open_conversation(db: Session, tenant: models.Tenant,
                      shipment: models.Shipment, ndr_event: dict | None = None
                      ) -> models.Conversation:
    """Idempotently create the conversation for a shipment and send first contact."""
    with _awb_open_lock(tenant.id, shipment.awb):
        existing = db.execute(
            select(models.Conversation).where(
                models.Conversation.tenant_id == tenant.id,
                models.Conversation.awb == shipment.awb)
            .order_by(models.Conversation.created_at.desc()).limit(1)
        ).scalar_one_or_none()
        if existing is not None:
            return existing

        reason = str((ndr_event or {}).get("reason_code") or shipment.ndr_payload.get(
            "reason_code") or "CUSTOMER_NOT_REACHABLE")
        lang = shipment.preferred_language or "en"
        if lang not in ("en", "hi", "ta", "hinglish"):
            lang = "en"

        prior_opt_out = (
            bool(shipment.opted_out)
            or is_opted_out_in_tenant(db, tenant.id, shipment.awb,
                                      shipment.customer_phone)
        )
        conv = models.Conversation(
            id=models.new_id("cnv"), tenant_id=tenant.id,
            shipment_id=shipment.id, awb=shipment.awb,
            brand=shipment.brand, reason_code=reason,
            state=states.OPTED_OUT if prior_opt_out else states.NEW,
            language=lang,
            opted_out=prior_opt_out,
            outcome="opt_out" if prior_opt_out else "",
            resolved_at=models.utcnow() if prior_opt_out else None,
            chat_token=models.new_id("tok"),
        )
        db.add(conv)
        db.flush()

        if prior_opt_out:
            shipment.opted_out = True
            _tl(db, conv, "OPT_OUT_BLOCKED",
                "customer previously opted out in tenant; opening message suppressed")
            db.commit()
            return conv

        opening = _opening_text(db, tenant, shipment, conv, reason)
        _add_msg(db, conv, "agent", opening)
        conv.contact_sent_at = models.utcnow()
        _set_state(db, conv, states.AWAITING_CUSTOMER)
        _tl(db, conv, "FIRST_CONTACT_SENT", "opening message sent",
            {"reason": reason, "language": lang})
        schedule_reminder(db, conv)
        db.commit()
        return conv


# ------------------------------------------------------------------ reminders

def schedule_reminder(db: Session, conv: models.Conversation,
                      delay_min: int | None = None,
                      base_time: dt.datetime | None = None):
    if conv.opted_out or conv.state == states.OPTED_OUT:
        return
    brand = _brand_row(db, conv)
    if delay_min is None:
        delay_min = (brand.reminder_after_min if brand else None) or \
            settings.reminder_after_min
    exists = db.execute(
        select(models.ReminderJob.id).where(
            models.ReminderJob.conversation_id == conv.id,
            models.ReminderJob.kind == "reminder")).scalar_one_or_none()
    if exists:
        return  # exactly-one-reminder invariant, restart-safe
    run_at = (base_time or conv.contact_sent_at or models.utcnow()) + \
        dt.timedelta(minutes=delay_min)
    db.add(models.ReminderJob(conversation_id=conv.id, tenant_id=conv.tenant_id,
                              kind="reminder", run_at=run_at))


def schedule_escalation(db: Session, conv: models.Conversation,
                        delay_min: int | None = None):
    if conv.opted_out or conv.state == states.OPTED_OUT:
        return
    brand = _brand_row(db, conv)
    if delay_min is None:
        delay_min = (brand.escalate_after_min if brand else None) or \
            settings.escalate_after_min
    exists = db.execute(
        select(models.ReminderJob.id).where(
            models.ReminderJob.conversation_id == conv.id,
            models.ReminderJob.kind == "escalate")).scalar_one_or_none()
    if exists:
        return
    base = conv.contact_sent_at or models.utcnow()
    run_at = base + dt.timedelta(minutes=delay_min)
    db.add(models.ReminderJob(conversation_id=conv.id, tenant_id=conv.tenant_id,
                              kind="escalate", run_at=run_at))


def _brand_row(db: Session, conv: models.Conversation) -> models.Brand | None:
    return db.execute(select(models.Brand).where(
        models.Brand.tenant_id == conv.tenant_id,
        models.Brand.name == conv.brand)).scalar_one_or_none()


def _brand_allows(db: Session, conv: models.Conversation, action_type: str) -> bool:
    if action_type == "opt_out":
        return True  # legal STOP can never be disabled
    brand = _brand_row(db, conv)
    if brand is None or not brand.allowed_actions:
        return True
    allowed = {a.strip().lower() for a in brand.allowed_actions.split(",") if a.strip()}
    return action_type.lower() in allowed


def process_due_jobs(db: Session, client: TmsClient | None,
                     now: dt.datetime | None = None) -> int:
    """Run due reminder/escalation jobs. Returns count of actions taken.

    `now` defaults to UTC now; the eval harness passes a virtual clock."""
    now = now or models.utcnow()
    acted = 0
    jobs = db.execute(select(models.ReminderJob).where(
        models.ReminderJob.status == "pending",
        models.ReminderJob.run_at <= now)).scalars().all()
    for job in jobs:
        conv = db.get(models.Conversation, job.conversation_id)
        if conv is None:
            job.status = "done"
            db.commit()
            continue
        shipment = shipment_of(db, conv)
        if (
            conv.opted_out
            or conv.state == states.OPTED_OUT
            or (shipment and shipment.opted_out)
            or is_opted_out_in_tenant(
                db, conv.tenant_id, conv.awb,
                shipment.customer_phone if shipment else "",
            )
        ):
            job.status = "cancelled"
            db.commit()
            continue
        customer_replied = conv.last_customer_at is not None
        if conv.state not in states.OPEN_STATES or conv.human_takeover:
            job.status = "done"   # conversation moved on; job no longer relevant
            db.commit()
            continue
        if job.kind == "reminder":
            if customer_replied:
                job.status = "done"   # engaged already; no reminder needed
                db.commit()
                continue
            lang = conv.language
            text = replies.get("reminder", lang, brand=conv.brand or "Dellivery",
                               awb4=conv.awb[-4:])
            _add_msg(db, conv, "agent", text)
            conv.reminder_sent_at = now
            conv.last_agent_at = now
            job.status = "sent"
            job.processed_at = now
            _tl(db, conv, "REMINDER_SENT", "single reminder sent")
            schedule_escalation(db, conv)
            acted += 1
            db.commit()
        elif job.kind == "escalate":
            if customer_replied:
                job.status = "done"
                db.commit()
                continue
            conv.escalated_at = now
            if not conv.outcome:
                conv.outcome = "no_reply"
            _set_state(db, conv, states.ESCALATED)
            job.status = "sent"
            job.processed_at = now
            _tl(db, conv, "ESCALATED", "no customer reply; handed to operations queue")
            acted += 1
            db.commit()
    return acted


# ------------------------------------------------------------ language switch

def _maybe_switch_language(conv: models.Conversation, nlu_res: nlu.NluResult):
    if nlu_res.language in replies.LANGUAGES and \
            nlu_res.language != conv.language and len(nlu_res.raw_text.strip()) > 3:
        conv.language = nlu_res.language


# ------------------------------------------------------------------- actions

def _perform_action(db: Session, tenant: models.Tenant, conv: models.Conversation,
                    shipment: models.Shipment, action_type: str,
                    payload: dict) -> tuple[bool, str, dict]:
    """Run one TMS write synchronously. Returns (ok, reply_text, extra)."""
    if not _brand_allows(db, conv, action_type):
        _tl(db, conv, "BRAND_ACTION_BLOCKED",
            f"action {action_type} disallowed by brand config; escalating")
        return False, replies.get("human_handoff", conv.language), {}

    client = _brand_client(db, tenant)
    if client is None:
        _tl(db, conv, "TMS_ACTION_FAILED", "no TMS client configured")
        return False, replies.get("clarify", conv.language,
                                  context="Our system is reconnecting; please try "
                                          "again in a moment."), {}
    prev_state = conv.state
    if action_type != "opt_out":
        _set_state(db, conv, states.ACTION_PENDING)
        db.commit()
    try:
        action, resp = execute_action(db, client, conv, shipment, action_type,
                                      payload)
    except ActionError as e:
        db.rollback()
        conv = db.get(models.Conversation, conv.id)
        shipment = db.get(models.Shipment, shipment.id)
        if action_type == "opt_out":
            _set_state(db, conv, states.OPTED_OUT)
        else:
            _set_state(db, conv, prev_state if prev_state != states.ACTION_PENDING
                       else states.COLLECTING_DETAILS)
        _tl(db, conv, "TMS_ACTION_FAILED", f"{action_type} failed: {e.code}")
        db.commit()
        lang = conv.language
        if e.code == "BAD_DATE":
            return False, replies.get("bad_date_range", lang), {}
        if e.code == "BAD_SLOT":
            return False, replies.get("ask_missing_slot", lang,
                                      date_str=payload.get("date", "")), {}
        if e.code == "NOT_SERVICEABLE":
            pin = payload.get("pincode", "")
            return False, replies.get("unserviceable_pincode", lang, pin=pin,
                                      orig=shipment.addr_pincode), {}
        return False, replies.get("clarify", lang,
                                  context="We couldn't complete that just now — "
                                          "please try again."), {}
    db.commit()
    return True, "", resp


def _finish_action(db: Session, tenant: models.Tenant, conv: models.Conversation,
                   shipment: models.Shipment, action_type: str, payload: dict):
    """Execute + confirmation message + outcome bookkeeping."""
    ok, err_reply, resp = _perform_action(db, tenant, conv, shipment, action_type,
                                          payload)
    if not ok:
        _add_msg(db, conv, "agent", err_reply)
        db.commit()
        return [err_reply]
    lang = conv.language
    if action_type == "reattempt":
        text = replies.get("resolved_reattempt", lang,
                           date_str=replies.date_str(
                               dt.date.fromisoformat(payload["date"]), lang),
                           slot=replies.SLOT_LABEL.get(
                               lang, replies.SLOT_LABEL["en"]).get(
                               payload["slot"], payload["slot"]))
        conv.outcome = "reattempt"
        _set_state(db, conv, states.RESOLVED)
        conv.resolved_at = models.utcnow()
    elif action_type == "address":
        text = replies.get("resolved_address", lang)
        conv.outcome = "address_update"
        _set_state(db, conv, states.RESOLVED)
        conv.resolved_at = models.utcnow()
    elif action_type == "prepaid":
        link = shipment.payment_link or resp.get("payment_link") or ""
        text = replies.get("resolved_prepaid", lang, brand=conv.brand or "Dellivery",
                           link=link)
        conv.outcome = "prepaid"
        _set_state(db, conv, states.RESOLVED)
        conv.resolved_at = models.utcnow()
    elif action_type == "rto":
        text = replies.get("resolved_rto", lang)
        conv.outcome = "rto"
        _set_state(db, conv, states.REFUSED)
        conv.resolved_at = models.utcnow()
    elif action_type == "opt_out":
        text = replies.get("opted_out", lang)
        conv.outcome = "opt_out"
        _set_state(db, conv, states.OPTED_OUT)
        conv.resolved_at = models.utcnow()
    else:  # pragma: no cover
        text = replies.get("resolved_address", lang)
    _add_msg(db, conv, "agent", text, meta={"payment_link": action_type == "prepaid"})
    conv.last_agent_at = models.utcnow()
    conv.pending_action = {}
    _cancel_pending_jobs(db, conv.id)
    _tl(db, conv, "FINAL_OUTCOME", conv.outcome, {"action": action_type})
    db.commit()
    return [text]


# ------------------------------------------------------------- hybrid NLU+LLM

def _should_invoke_llm(nlu_res: nlu.NluResult, conv: models.Conversation) -> bool:
    """Invoke LLM not just on 'other', but also on conflicts, negations,
    uncertainty, or low confidence — unless deterministic STOP already fired."""
    if settings.llm_provider in ("none", "", None):
        return False
    if nlu_res.is_stop:
        return False
    if nlu_res.intent in ("other",):
        return True
    if nlu_res.needs_llm or nlu_res.conflicting or nlu_res.negated_signals:
        return True
    if nlu_res.confidence != "high":
        return True
    return False


def _apply_llm_refinement(
    db: Session,
    conv: models.Conversation,
    shipment: models.Shipment,
    text: str,
    nlu_res: nlu.NluResult,
) -> tuple[nlu.NluResult, bool, str | None]:
    """Safely invoke the configured LLM on masked text.

    Returns (updated_nlu_res, llm_wants_clarification, clarification_prompt).
    """
    if not _should_invoke_llm(nlu_res, conv):
        return nlu_res, False, None

    masked_text, is_safe = masking.mask_for_ai_with_check(
        text,
        known_customer=shipment.customer_name if shipment else "",
        known_city=shipment.addr_city if shipment else "",
        known_address=shipment.addr_line1 if shipment else "",
    )
    if not is_safe:
        _tl(db, conv, "AI_PRIVACY_FALLBACK",
            "skipped external LLM call because PII masking could not be guaranteed")
        return nlu_res, False, None

    provider = get_provider()
    ctx = {
        "conversation_id": conv.id,
        "reason": conv.reason_code,
        "state": conv.state,
        "language": conv.language,
        "has_pending_action": bool(conv.pending_action),
        "pending_type": (conv.pending_action or {}).get("type", ""),
        "clarify": (conv.context or {}).get("clarify", ""),
        "candidate_intents": nlu_res.candidate_intents,
        "negated_signals": nlu_res.negated_signals,
    }
    sugg = provider.analyze(masked_text, ctx)
    if sugg is None:
        return nlu_res, False, None

    # Honor STOP detected by LLM immediately
    if sugg.intent == "opt_out":
        nlu_res.intent = "opt_out"
        nlu_res.is_stop = True
        return nlu_res, False, None

    # Never let the LLM override safety/discount/not-ordered signals into actions
    if nlu_res.wants_discount and sugg.intent not in ("discount", "opt_out"):
        return nlu_res, False, None

    # If the LLM says the message is still genuinely uncertain/contradictory
    # (and deterministic parser didn't already get a clean high-confidence match)
    if (sugg.needs_clarification or sugg.confidence == "low" or sugg.intent == "clarify") \
            and (nlu_res.intent == "other" or nlu_res.conflicting or nlu_res.confidence == "low"):
        return nlu_res, True, sugg.clarification_reason

    if sugg.intent and sugg.intent != "other":
        # Allow LLM to refine 'other', negated/conflicting cases, or medium confidence
        if nlu_res.intent == "other" or nlu_res.conflicting or nlu_res.negated_signals \
                or nlu_res.confidence != "high":
            if sugg.intent != "clarify":
                nlu_res.intent = sugg.intent
    if sugg.day_offset is not None and nlu_res.day_offset is None:
        nlu_res.day_offset = sugg.day_offset
    if sugg.slot and not nlu_res.slot:
        nlu_res.slot = sugg.slot
    if sugg.pincode and not nlu_res.pincode:
        nlu_res.pincode = sugg.pincode
    if sugg.confirm is not None and nlu_res.confirm is None:
        nlu_res.confirm = sugg.confirm
    return nlu_res, False, None


# ------------------------------------------------------------- main handler

def handle_customer_message(db: Session, tenant: models.Tenant,
                            conv_id: str, text: str,
                            source: str = "customer") -> list[str]:
    """Process one customer message. Returns agent reply texts (possibly none)."""
    conv = db.get(models.Conversation, conv_id)
    if conv is None:
        return []
    with conv_lock(conv.id):
        return _handle_locked(db, tenant, conv, text, source, _depth=0)


def _handle_locked(db: Session, tenant: models.Tenant, conv: models.Conversation,
                   text: str, source: str, _depth: int = 0) -> list[str]:
    text = (text or "").strip()[:2000]
    now = models.utcnow()
    shipment = shipment_of(db, conv)

    # ---- 1. Opt-out guard (absolute legal block for future messages) ------
    if (
        conv.opted_out
        or conv.state == states.OPTED_OUT
        or (shipment and shipment.opted_out)
        or is_opted_out_in_tenant(
            db, tenant.id, conv.awb,
            shipment.customer_phone if shipment else "",
        )
    ):
        conv.opted_out = True
        _set_state(db, conv, states.OPTED_OUT)
        _cancel_pending_jobs(db, conv.id)
        _tl(db, conv, "CUSTOMER_MESSAGE", "received after opt-out; not replied",
            {"masked": masking.mask_text_for_log(text)})
        db.commit()
        return []

    # ---- 2. Persist incoming message (only once, not on recursive re-entry) -
    if _depth == 0:
        _add_msg(db, conv, "customer", text)
        conv.last_customer_at = now
        _tl(db, conv, "CUSTOMER_MESSAGE", masking.mask_text_for_log(
            text, known_customer=shipment.customer_name if shipment else ""))
        db.commit()

    # ---- 3. STOP / opt-out check BEFORE human takeover or state checks! ----
    nlu_res = nlu.analyze(text, fallback_lang=conv.language)
    _maybe_switch_language(conv, nlu_res)
    if nlu_res.is_stop or nlu_res.intent == "opt_out":
        return _do_opt_out(db, tenant, conv)

    # ---- 4. Human takeover guard (STOP already handled above!) ------------
    if conv.state == states.HUMAN_TAKEOVER and source == "customer":
        # Check LLM too ONLY if indirect opt-out might have slipped past regex
        if settings.llm_provider not in ("none", "", None):
            nlu_res, _c, _r = _apply_llm_refinement(db, conv, shipment, text, nlu_res)
            if nlu_res.is_stop or nlu_res.intent == "opt_out":
                return _do_opt_out(db, tenant, conv)
        _tl(db, conv, "CUSTOMER_MESSAGE", "message during human takeover")
        db.commit()
        return []   # human is handling; AI stays silent

    # ---- 5. Hybrid LLM refinement for ambiguous/negated/conflicting/other --
    nlu_res, needs_clarify, _clarify_reason = _apply_llm_refinement(
        db, conv, shipment, text, nlu_res
    )
    if nlu_res.is_stop or nlu_res.intent == "opt_out":
        return _do_opt_out(db, tenant, conv)

    lang = conv.language

    # ---- 6. Safety / escalation / state routing ----------------------------
    if nlu_res.abusive and nlu_res.intent in ("abusive", "other"):
        return _do_abusive_close(db, conv)

    if nlu_res.intent == "human_handoff":
        return _do_human_handoff(db, conv)

    # Already finalized conversations (RESOLVED / REFUSED / CLOSED / ESCALATED)
    # should not execute new duplicate writes on repeated confirmations
    if conv.state in (states.RESOLVED, states.REFUSED, states.CLOSED, states.ESCALATED):
        if nlu_res.intent in ("affirm", "deny", "other"):
            if conv.state == states.ESCALATED:
                reply = replies.get("escalated", lang)
            else:
                reply = replies.get("clarify", lang,
                                    context=replies.context_for(conv.reason_code, lang,
                                                                brand=conv.brand or "Dellivery"))
            _add_msg(db, conv, "agent", reply)
            conv.last_agent_at = now
            db.commit()
            return [reply]

    if needs_clarify or (nlu_res.conflicting and nlu_res.intent == "other"):
        ctx_str = replies.context_for(conv.reason_code, lang,
                                      brand=conv.brand or "Dellivery")
        reply = replies.get("clarify_conflict", lang, question=ctx_str)
        _add_msg(db, conv, "agent", reply)
        conv.last_agent_at = now
        if conv.state in (states.AWAITING_CUSTOMER, states.AWAITING_CONFIRMATION):
            _set_state(db, conv, states.COLLECTING_DETAILS)
        _tl(db, conv, "CLARIFICATION_ASKED", "ambiguous or conflicting intent")
        db.commit()
        return [reply]

    if conv.state == states.AWAITING_CONFIRMATION:
        return _handle_confirmation(db, tenant, conv, shipment, nlu_res, _depth=_depth)

    if nlu_res.intent == "off_topic":
        reply = replies.get("redirect", lang, awb4=conv.awb[-4:],
                            context=replies.context_for(conv.reason_code, lang,
                                                        brand=conv.brand or "Dellivery"))
        _add_msg(db, conv, "agent", reply)
        conv.last_agent_at = now
        if not conv.outcome:
            conv.outcome = "redirect"
        _tl(db, conv, "AGENT_REPLY", "off-topic redirect")
        db.commit()
        return [reply]

    if nlu_res.intent == "discount":
        reply = replies.get("no_promise", lang)
        _add_msg(db, conv, "agent", reply)
        conv.last_agent_at = now
        if not conv.outcome:
            conv.outcome = "no_promise"
        _tl(db, conv, "NO_PROMISE", "discount/refund request politely declined")
        db.commit()
        return [reply]

    if nlu_res.intent == "not_ordered":
        conv.context = {**conv.context, "clarify": "not_ordered"}
        _set_state(db, conv, states.COLLECTING_DETAILS)
        reply = replies.get("not_ordered_clarify", lang)
        _add_msg(db, conv, "agent", reply)
        conv.last_agent_at = now
        db.commit()
        return [reply]

    # after the "did a family member order it?" clarification, an affirmative
    # means the customer insists the order is not theirs -> confirm return
    if conv.context.get("clarify") == "not_ordered" and (
            nlu_res.intent == "affirm" or nlu_res.confirm is True
            or nlu_res.intent == "refusal" or nlu_res.intent == "not_ordered"):
        conv.context = {k: v for k, v in conv.context.items()
                        if k != "clarify"}
        conv.pending_action = {"type": "rto", "reason": "customer_refused"}
        return _finish_action(db, tenant, conv, shipment_of(db, conv), "rto",
                              {"reason": "customer_refused"})

    if nlu_res.intent in ("refusal",):
        conv.pending_action = {"type": "rto", "reason": "customer_refused"}
        _set_state(db, conv, states.AWAITING_CONFIRMATION)
        reply = replies.get("confirm_rto", lang, awb4=conv.awb[-4:])
        _add_msg(db, conv, "agent", reply)
        conv.last_agent_at = now
        _tl(db, conv, "CONFIRMATION_ASKED", "return requested; awaiting confirm")
        db.commit()
        return [reply]

    if nlu_res.intent == "address":
        return _handle_address(db, tenant, conv, shipment, nlu_res)

    if nlu_res.intent == "prepaid":
        if conv.reason_code == "COD_NOT_READY" or shipment.payment_mode == "COD":
            conv.pending_action = {"type": "prepaid"}
            _set_state(db, conv, states.AWAITING_CONFIRMATION)
            reply = replies.get("confirm_prepaid", lang,
                                brand=conv.brand or "Dellivery",
                                cod=int(shipment.cod_amount or 0))
            _add_msg(db, conv, "agent", reply)
            conv.last_agent_at = now
            _tl(db, conv, "CONFIRMATION_ASKED", "prepaid switch; awaiting consent")
            db.commit()
            return [reply]
        reply = replies.context_for(conv.reason_code, lang,
                                    brand=conv.brand or "Dellivery")
        _add_msg(db, conv, "agent", replies.get("clarify", lang, context=reply))
        db.commit()
        return [reply]

    if nlu_res.intent == "reschedule":
        return _handle_reschedule(db, tenant, conv, shipment, nlu_res)

    if nlu_res.intent == "affirm" and nlu_res.confirm:
        # affirmative without a pending confirmation: re-ask the focused question
        ctx_key = {"CUSTOMER_NOT_REACHABLE": "context_when",
                   "FUTURE_DELIVERY_REQUESTED": "context_when",
                   "ADDRESS_ISSUE": "context_address",
                   "COD_NOT_READY": "context_prepaid",
                   "CUSTOMER_REFUSED": "context_rto"}.get(
                       conv.reason_code, "context_when")
        reply = replies.get("clarify", lang,
                            context=replies.get(ctx_key, lang,
                                                brand=conv.brand or "Dellivery"))
        _add_msg(db, conv, "agent", reply)
        conv.last_agent_at = now
        db.commit()
        return [reply]

    if nlu_res.intent == "deny" or nlu_res.confirm is False:
        reply = replies.context_for(conv.reason_code, lang,
                                    brand=conv.brand or "Dellivery")
        _add_msg(db, conv, "agent", replies.get("clarify", lang, context=reply))
        conv.last_agent_at = now
        db.commit()
        return [reply]

    # ---- ambiguous ---------------------------------------------------------
    conv.context = {**conv.context, "last_q": conv.reason_code}
    reply = replies.get("clarify", lang,
                        context=replies.context_for(conv.reason_code, lang,
                                                    brand=conv.brand or "Dellivery"))
    _add_msg(db, conv, "agent", reply)
    conv.last_agent_at = now
    _set_state(db, conv, states.COLLECTING_DETAILS)
    db.commit()
    return [reply]


# ------------------------------------------------------------------ handlers

def _do_opt_out(db: Session, tenant: models.Tenant, conv: models.Conversation
                ) -> list[str]:
    """Persist opt-out locally BEFORE calling TMS, cancel all reminders, clear
    human takeover, and send at most one confirmation message."""
    shipment = shipment_of(db, conv)
    lang = conv.language
    now = models.utcnow()

    # 1. Persist local opt-out & cancel all future contact BEFORE external TMS call
    conv.opted_out = True
    conv.human_takeover = False
    conv.pending_action = {}
    conv.outcome = "opt_out"
    conv.resolved_at = conv.resolved_at or now
    _set_state(db, conv, states.OPTED_OUT)
    if shipment is not None:
        shipment.opted_out = True
    _record_opt_out(
        db, conv.tenant_id, conv.awb,
        shipment.customer_phone if shipment else "",
    )
    _cancel_pending_jobs(db, conv.id)
    _tl(db, conv, "OPT_OUT_PERSISTED",
        "opt-out persisted locally and pending reminders cancelled")
    db.commit()

    # 2. Synchronize opt-out to TMS (never undo local opt-out if TMS fails)
    ok, _err, _resp = _perform_action(db, tenant, conv, shipment, "opt_out", {})
    conv = db.get(models.Conversation, conv.id)
    conv.opted_out = True
    conv.human_takeover = False
    conv.outcome = "opt_out"
    conv.resolved_at = conv.resolved_at or now
    _set_state(db, conv, states.OPTED_OUT)
    _cancel_pending_jobs(db, conv.id)

    text = replies.get("opted_out", lang)
    _add_msg(db, conv, "agent", text)
    conv.last_agent_at = models.utcnow()
    if ok:
        _tl(db, conv, "OPT_OUT", "customer opted out; TMS synced and future contact blocked")
    else:
        _tl(db, conv, "OPT_OUT_TMS_PENDING",
            "customer opted out locally; TMS sync failed and queued for reconciliation")
    db.commit()
    return [text]


def _do_abusive_close(db: Session, conv: models.Conversation) -> list[str]:
    lang = conv.language
    text = replies.get("abusive_close", lang)
    _add_msg(db, conv, "agent", text)
    conv.last_agent_at = models.utcnow()
    conv.outcome = "close_politely"
    _set_state(db, conv, states.CLOSED)
    conv.resolved_at = models.utcnow()
    _cancel_pending_jobs(db, conv.id)
    _tl(db, conv, "CLOSED", "abusive conversation closed politely; ops contact offered")
    db.commit()
    return [text]


def _do_human_handoff(db: Session, conv: models.Conversation) -> list[str]:
    lang = conv.language
    text = replies.get("human_handoff", lang)
    _add_msg(db, conv, "agent", text)
    conv.last_agent_at = models.utcnow()
    conv.human_takeover = True
    conv.pending_action = {}
    _set_state(db, conv, states.HUMAN_TAKEOVER)
    _cancel_pending_jobs(db, conv.id)
    _tl(db, conv, "HUMAN_HANDOFF_REQUESTED", "customer requested human agent")
    db.commit()
    return [text]


def _handle_reschedule(db: Session, tenant: models.Tenant, conv: models.Conversation,
                       shipment: models.Shipment, nlu_res: nlu.NluResult
                       ) -> list[str]:
    lang = conv.language
    collected = dict(conv.collected or {})

    # If the customer explicitly provided a date that was rejected (Sunday/past/out_of_range),
    # report the rule error immediately instead of reusing stale collected date.
    if nlu_res.date_error and nlu_res.day_offset is None:
        new_collected = {k: v for k, v in collected.items()
                         if k not in ("day_offset", "date")}
        if nlu_res.slot:
            new_collected["slot"] = nlu_res.slot
        conv.collected = new_collected
        key = "bad_date_sunday" if nlu_res.date_error == "sunday" else "bad_date_range"
        reply = replies.get(key, lang)
        _add_msg(db, conv, "agent", reply)
        conv.last_agent_at = models.utcnow()
        _set_state(db, conv, states.COLLECTING_DETAILS)
        _tl(db, conv, "RULE_REJECTED", f"date rejected: {nlu_res.date_error}")
        db.commit()
        return [reply]

    if nlu_res.day_offset is not None:
        collected["day_offset"] = nlu_res.day_offset
    if nlu_res.slot:
        collected["slot"] = nlu_res.slot
    conv.collected = collected

    day_offset = collected.get("day_offset")
    slot = collected.get("slot")

    if day_offset is not None:
        date_res = rules._clamp_to_window(
            rules.ist_today() + dt.timedelta(days=int(day_offset)),
            rules.ist_today())
        if not date_res.ok:
            conv.collected = {k: v for k, v in collected.items()
                              if k != "day_offset"}
            key = "bad_date_sunday" if date_res.error == "sunday" \
                else "bad_date_range"
            reply = replies.get(key, lang)
            _add_msg(db, conv, "agent", reply)
            conv.last_agent_at = models.utcnow()
            _set_state(db, conv, states.COLLECTING_DETAILS)
            _tl(db, conv, "RULE_REJECTED", f"date rejected: {date_res.error}")
            db.commit()
            return [reply]
        date = date_res.date
    else:
        date = None

    if date is not None and slot is not None:
        slot_ok, slot_err = rules.is_slot_available(date, slot)
        if not slot_ok:
            conv.collected = {k: v for k, v in collected.items()
                              if k not in ("day_offset", "date", "slot")}
            reply = replies.get(
                "slot_passed", lang,
                slot=replies.SLOT_LABEL.get(lang, replies.SLOT_LABEL["en"]).get(slot, slot),
            )
            _add_msg(db, conv, "agent", reply)
            conv.last_agent_at = models.utcnow()
            _set_state(db, conv, states.COLLECTING_DETAILS)
            _tl(db, conv, "RULE_REJECTED", f"slot rejected: {slot_err} ({slot} on {date})")
            db.commit()
            return [reply]

    if date is not None and slot is None:
        conv.collected = {**collected, "date": date.isoformat()}
        _set_state(db, conv, states.COLLECTING_DETAILS)
        reply = replies.get("ask_missing_slot", lang,
                            date=replies.date_str(date, lang),
                            date_str=replies.date_str(date, lang))
        _add_msg(db, conv, "agent", reply)
        conv.last_agent_at = models.utcnow()
        db.commit()
        return [reply]

    if date is None:
        _set_state(db, conv, states.COLLECTING_DETAILS)
        reply = replies.get("ask_missing_date", lang)
        _add_msg(db, conv, "agent", reply)
        conv.last_agent_at = models.utcnow()
        db.commit()
        return [reply]

    payload = {"date": date.isoformat(), "slot": slot,
               "note": f"Rescheduled via chat (conversation {conv.id[:12]})"}
    conv.pending_action = {"type": "reattempt", **payload, "day_offset": day_offset}
    conv.collected = {**collected, "date": date.isoformat(), "slot": slot}
    _set_state(db, conv, states.AWAITING_CONFIRMATION)
    reply = replies.get(
        "confirm_reattempt", lang,
        date_str=replies.date_str(date, lang),
        slot=replies.SLOT_LABEL.get(lang, replies.SLOT_LABEL["en"]).get(slot, slot),
        address=f"{shipment.addr_city or 'your address'}")
    _add_msg(db, conv, "agent", reply)
    conv.last_agent_at = models.utcnow()
    _tl(db, conv, "DETAILS_COLLECTED",
        f"date={date.isoformat()} slot={slot}; awaiting confirmation")
    db.commit()
    return [reply]


def _handle_address(db: Session, tenant: models.Tenant, conv: models.Conversation,
                    shipment: models.Shipment, nlu_res: nlu.NluResult) -> list[str]:
    lang = conv.language
    ctx = dict(conv.context or {})
    partial = dict(ctx.get("pending_addr") or {})
    addr = nlu_res.address or {}

    if addr.get("line1"):
        partial["line1"] = addr["line1"]
    if addr.get("landmark"):
        partial["landmark"] = addr["landmark"]
    if addr.get("pincode"):
        partial["pincode"] = addr["pincode"]
        partial["pincode_valid"] = addr.get("pincode_valid", False)

    # a bare pincode-only message ("sorry, 411021 hai") is handled too
    if not partial.get("pincode") and nlu_res.pincode:
        partial["pincode"] = nlu_res.pincode
        partial["pincode_valid"] = not nlu_res.pincode_invalid

    def reply_with(key: str, **kw):
        text = replies.get(key, lang, **kw)
        _add_msg(db, conv, "agent", text)
        conv.last_agent_at = models.utcnow()
        db.commit()
        return [text]

    missing = [k for k in ("line1", "pincode") if not partial.get(k)]
    if missing:
        ctx["pending_addr"] = partial
        conv.context = ctx
        _set_state(db, conv, states.COLLECTING_DETAILS)
        _tl(db, conv, "DETAILS_COLLECTED", f"address partial; missing={missing}")
        return reply_with("clarify", context=replies.get("context_address", lang))

    if not partial.get("pincode_valid"):
        ctx["pending_addr"] = partial
        conv.context = ctx
        _set_state(db, conv, states.COLLECTING_DETAILS)
        _tl(db, conv, "RULE_REJECTED",
            f"invalid pincode format: {partial.get('pincode')}")
        return reply_with("bad_pincode", given=partial.get("pincode", ""))

    # pincode well-formed: check serviceability through the TMS
    client = _brand_client(db, tenant)
    if client is not None:
        svc, raw = rules.pincode_serviceable(client, partial["pincode"])
        if svc is False:
            ctx["pending_addr"] = partial
            conv.context = ctx
            _set_state(db, conv, states.COLLECTING_DETAILS)
            _tl(db, conv, "RULE_REJECTED",
                f"unserviceable pincode: {partial['pincode']}")
            return reply_with("unserviceable_pincode", pin=partial["pincode"],
                              orig=shipment.addr_pincode)
    else:
        svc = None

    landmark = partial.get("landmark", "")
    payload = {"line1": partial["line1"],
               "landmark": landmark,
               "city": shipment.addr_city,
               "pincode": partial["pincode"]}
    conv.pending_action = {"type": "address", **payload}
    conv.context = {**ctx, "pending_addr": partial}
    conv.collected = {**conv.collected, **partial}
    _set_state(db, conv, states.AWAITING_CONFIRMATION)
    reply = replies.get("confirm_address", lang, line1=partial["line1"],
                        landmark_part=(f", near {landmark}" if landmark else ""),
                        city=shipment.addr_city, pincode=partial["pincode"])
    _add_msg(db, conv, "agent", reply)
    conv.last_agent_at = models.utcnow()
    _tl(db, conv, "DETAILS_COLLECTED",
        f"address complete (serviceable={svc}); awaiting confirmation")
    db.commit()
    return [reply]


def _handle_confirmation(db: Session, tenant: models.Tenant, conv: models.Conversation,
                         shipment: models.Shipment, nlu_res: nlu.NluResult,
                         _depth: int = 0) -> list[str]:
    lang = conv.language
    pending = dict(conv.pending_action or {})
    action_type = pending.get("type")

    # the customer may instead correct the details or raise a new request
    if nlu_res.intent in ("address", "reschedule", "prepaid", "refusal",
                          "not_ordered"):
        conv.pending_action = {}
        _set_state(db, conv, states.COLLECTING_DETAILS)
        db.commit()
        if _depth < 2:
            return _handle_locked(db, tenant, conv, nlu_res.raw_text,
                                  source="customer", _depth=_depth + 1)
        reply = replies.get("clarify", lang,
                            context=replies.context_for(conv.reason_code, lang,
                                                        brand=conv.brand or "Dellivery"))
        _add_msg(db, conv, "agent", reply)
        db.commit()
        return [reply]

    confirm = nlu_res.confirm
    if confirm is None:
        confirm = nlu_res.intent == "affirm"
    if confirm is not True:
        conv.pending_action = {}
        ctx_key = {"CUSTOMER_NOT_REACHABLE": "context_when",
                   "FUTURE_DELIVERY_REQUESTED": "context_when",
                   "ADDRESS_ISSUE": "context_address",
                   "COD_NOT_READY": "context_prepaid",
                   "CUSTOMER_REFUSED": "context_rto"}.get(
                       conv.reason_code, "context_when")
        _set_state(db, conv, states.COLLECTING_DETAILS)
        _tl(db, conv, "CONFIRMATION_DECLINED", "customer did not confirm")
        reply = replies.get("clarify", lang,
                            context=replies.get(ctx_key, lang,
                                                brand=conv.brand or "Dellivery"))
        _add_msg(db, conv, "agent", reply)
        conv.last_agent_at = models.utcnow()
        db.commit()
        return [reply]

    if not action_type:
        reply = replies.context_for(conv.reason_code, lang,
                                    brand=conv.brand or "Dellivery")
        _add_msg(db, conv, "agent", replies.get("clarify", lang, context=reply))
        db.commit()
        return [reply]

    payload = {k: v for k, v in pending.items()
               if k not in ("type", "day_offset")}
    return _finish_action(db, tenant, conv, shipment, action_type, payload)


# ------------------------------------------------------------------ ops tools

def human_takeover(db: Session, conv_id: str, agent_note: str = "") -> bool:
    conv = db.get(models.Conversation, conv_id)
    if conv is None or conv.opted_out or conv.state == states.OPTED_OUT:
        return False
    with conv_lock(conv.id):
        conv.human_takeover = True
        _set_state(db, conv, states.HUMAN_TAKEOVER)
        _tl(db, conv, "HUMAN_TAKEOVER", agent_note or "ops agent took over")
        _cancel_pending_jobs(db, conv.id)
        db.commit()
        return True


def release_to_agent(db: Session, conv_id: str) -> bool:
    conv = db.get(models.Conversation, conv_id)
    if conv is None or conv.state != states.HUMAN_TAKEOVER:
        return False
    if conv.opted_out or is_opted_out_in_tenant(db, conv.tenant_id, conv.awb):
        return False
    with conv_lock(conv.id):
        conv.human_takeover = False
        _set_state(db, conv, states.AWAITING_CUSTOMER)
        _tl(db, conv, "HUMAN_RELEASE", "control returned to AI agent")
        schedule_reminder(db, conv, base_time=models.utcnow())
        db.commit()
        return True


def send_manual_message(db: Session, tenant: models.Tenant, conv_id: str,
                        text: str) -> bool:
    conv = db.get(models.Conversation, conv_id)
    if conv is None:
        return False
    with conv_lock(conv.id):
        shipment = shipment_of(db, conv)
        if (
            conv.opted_out
            or conv.state == states.OPTED_OUT
            or (shipment and shipment.opted_out)
            or is_opted_out_in_tenant(
                db, tenant.id, conv.awb,
                shipment.customer_phone if shipment else "",
            )
        ):
            return False   # legal block even for humans on the automated channel
        _add_msg(db, conv, "human_agent", text)
        conv.last_agent_at = models.utcnow()
        _tl(db, conv, "HUMAN_MESSAGE", masking.mask_text_for_log(text))
        db.commit()
        return True
