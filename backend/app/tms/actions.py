"""Idempotent TMS action executor.

Every logical action gets a stable Idempotency-Key derived from
(tenant, awb, action_type, canonical payload). The key is persisted in
`action_executions` and reused verbatim on every retry — a retry can never
mint a fresh key, so the TMS deduplicates writes even when the response of a
successful write is lost.

Uncertain outcomes (timeout / transport error after send) are reconciled by
reading the shipment back and comparing observable state — not by guessing.

Concurrency: the row is claimed with a unique insert; a second worker that
tries to execute the same logical action finds the existing row and either
returns the cached success or re-checks it, never double-executes.
"""
from __future__ import annotations

import hashlib
import json
import logging
import time
from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import models
from ..safety import masking
from ..tms.client import (
    TmsClient, TmsError, TmsTransportError, TmsServerError, TmsRateLimited,
    TmsValidationError,
)

log = logging.getLogger("tms.actions")

ACTION_TYPES = {"reattempt", "address", "prepaid", "rto", "opt_out"}


class ActionError(Exception):
    def __init__(self, message: str, code: str = "ERROR", status: int = 0):
        super().__init__(message)
        self.code = code
        self.status = status


def idempotency_key_for(tenant_id: str, awb: str, action_type: str,
                        payload: dict) -> str:
    """Deterministic key for a logical action — stable across restarts/retries."""
    canonical = json.dumps(payload, sort_keys=True, separators=(",", ":"),
                           ensure_ascii=False)
    raw = f"{tenant_id}|{awb}|{action_type}|{canonical}"
    return hashlib.sha256(raw.encode()).hexdigest()[:40]


def _now():
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _reconcile(client: TmsClient, awb: str, action_type: str, payload: dict,
               resp: dict) -> bool:
    """Check the shipment read-back to confirm the action truly happened."""
    try:
        shp = client.get_shipment(awb)
    except TmsError as e:
        log.warning("reconcile_read_failed awb=%s err=%s", awb, e.code)
        return False
    if action_type == "reattempt":
        na = shp.get("next_attempt") or {}
        ok = (na.get("date") == payload.get("date")
              and na.get("slot") == payload.get("slot")
              and shp.get("status") == "REATTEMPT_SCHEDULED")
        return ok or _timeline_has(shp, "REATTEMPT_SCHEDULED", payload)
    if action_type == "address":
        addr = shp.get("address") or {}
        if addr.get("pincode") != payload.get("pincode"):
            return False
        if (addr.get("line1") or "").strip().lower() != (
                payload.get("line1") or "").strip().lower():
            return False
        want_lm = (payload.get("landmark") or "").strip().lower()
        if want_lm and (addr.get("landmark") or "").strip().lower() != want_lm:
            return False
        want_city = (payload.get("city") or "").strip().lower()
        if want_city and (addr.get("city") or "").strip().lower() != want_city:
            return False
        return True
    if action_type == "prepaid":
        return str(shp.get("payment_mode", "")).upper() in ("PREPAID", "PREPAID_PENDING")
    if action_type == "rto":
        return shp.get("status") == "RTO_CONFIRMED" or _timeline_has(shp, "RTO_CONFIRMED")
    if action_type == "opt_out":
        return bool(shp.get("opted_out"))
    return False


def _timeline_has(shp: dict, event: str, payload: dict | None = None) -> bool:
    for t in shp.get("timeline") or []:
        if t.get("event") != event:
            continue
        if payload and event == "REATTEMPT_SCHEDULED":
            detail = str(t.get("detail", ""))
            if payload.get("date") in detail and payload.get("slot", "") in detail:
                return True
        else:
            return True
    return False


def execute_action(
    db: Session,
    client: TmsClient,
    conversation: models.Conversation,
    shipment: models.Shipment,
    action_type: str,
    payload: dict,
    max_reconcile_rounds: int = 3,
) -> tuple[models.ActionExecution, dict]:
    """Execute (or reuse) a TMS write. Returns (execution, response).

    Guarantees:
    - same logical action -> same idempotency key -> no duplicate TMS writes;
    - status is 'succeeded' only after confirmation or reconciliation;
    - concurrent execution of the same logical action is prevented.
    """
    key = idempotency_key_for(conversation.tenant_id, shipment.awb, action_type, payload)

    # 1. fast path: existing execution
    existing = db.execute(
        select(models.ActionExecution).where(
            models.ActionExecution.idempotency_key == key)).scalar_one_or_none()
    if existing is None:
        action = models.ActionExecution(
            id=models.new_id("act"),
            tenant_id=conversation.tenant_id,
            conversation_id=conversation.id,
            shipment_id=shipment.id,
            awb=shipment.awb,
            action_type=action_type,
            payload=dict(payload),
            idempotency_key=key,
            status="pending",
        )
        db.add(action)
        try:
            db.commit()
        except IntegrityError:
            # another worker inserted the same logical action first
            db.rollback()
            existing = db.execute(
                select(models.ActionExecution).where(
                    models.ActionExecution.idempotency_key == key)
            ).scalar_one_or_none()
            if existing is None:
                raise ActionError("could not claim action", code="CLAIM_FAILED")
            action = existing
        else:
            db.refresh(action)
            action = db.get(models.ActionExecution, action.id)
    else:
        action = existing

    # 2. already succeeded -> return cached result (no second write)
    if action.status == "succeeded":
        log.info("action_cache_hit key=%s type=%s awb=%s",
                 action.idempotency_key[:8], action_type, shipment.awb)
        return action, dict(action.response or {})

    # 2b. restart/recovery path: if an earlier attempt left the row pending/uncertain,
    # reconcile by reading the shipment BEFORE retrying the POST.
    if action.status in ("pending", "uncertain") and action.attempts > 0:
        if _reconcile(client, shipment.awb, action_type, payload, {}):
            action.status = "succeeded"
            action.confirmed_at = _now()
            action.last_error = ""
            action.response = action.response or {}
            _tl(db, conversation, shipment, "TMS_ACTION_RECONCILED",
                f"{action_type} recovered via shipment read",
                {"key": action.idempotency_key[:8]})
            db.commit()
            _sync_shipment_after(db, conversation, shipment, action_type,
                                 payload, action.response or {})
            db.commit()
            return action, (action.response or {})

    # 3. do the write (retries reuse the SAME key)
    max_total_attempts = 6
    attempts = action.attempts
    # If recovering after exhausted attempts (e.g. process restart), allow 2 recovery tries
    limit = max(max_total_attempts, attempts + 2) if action.status == "uncertain" else max_total_attempts
    response: dict = {}
    while attempts < limit:
        attempts += 1
        action.attempts = attempts
        _tl(db, conversation, shipment, "TMS_ACTION_REQUESTED",
            f"{action_type} attempt {attempts}",
            {"key": action.idempotency_key[:8], "payload":
             masking.mask_payload_for_response(payload)})
        db.commit()
        try:
            if action_type == "reattempt":
                response = client.reattempt(
                    shipment.awb, payload["date"], payload["slot"],
                    payload.get("note", "Rescheduled via chat assistant"), key)
            elif action_type == "address":
                response = client.update_address(
                    shipment.awb, payload["line1"], payload.get("landmark", ""),
                    payload.get("city", shipment.addr_city), payload["pincode"], key)
            elif action_type == "prepaid":
                response = client.switch_prepaid(shipment.awb, key)
            elif action_type == "rto":
                response = client.confirm_rto(
                    shipment.awb, payload.get("reason", "customer_refused"), key)
            elif action_type == "opt_out":
                response = client.opt_out(shipment.awb, key)
            else:
                raise ActionError(f"unknown action {action_type}", code="BAD_ACTION")
        except (TmsValidationError,) as e:
            action.status = "failed"
            action.last_error = f"{e.code}: {e}"
            action.confirmed_at = None
            _tl(db, conversation, shipment, "TMS_ACTION_FAILED",
                f"{action_type} rejected: {e.code}", {"code": e.code})
            db.commit()
            raise ActionError(str(e), code=e.code, status=e.status) from e
        except (TmsTransportError, TmsServerError, TmsRateLimited, TmsError) as e:
            action.status = "uncertain"
            action.last_error = f"{type(e).__name__}: {e}"
            _tl(db, conversation, shipment, "TMS_ACTION_RETRY",
                f"{action_type} uncertain ({type(e).__name__}); reconciling",
                {"code": getattr(e, "code", "")})
            db.commit()
        else:
            action.status = "succeeded"
            action.response = _safe_response(action_type, response)
            action.confirmed_at = _now()
            action.last_error = ""
            _tl(db, conversation, shipment, "TMS_ACTION_SUCCEEDED",
                f"{action_type} confirmed",
                {"key": action.idempotency_key[:8]})
            db.commit()
            _sync_shipment_after(db, conversation, shipment, action_type, payload, response)
            db.commit()
            return action, response

        # 4. uncertain: reconcile with reads; retry with the SAME key only if
        #    reconciliation proves the write did not land.
        for _ in range(max_reconcile_rounds):
            if _reconcile(client, shipment.awb, action_type, payload, response):
                action.status = "succeeded"
                action.confirmed_at = _now()
                action.last_error = ""
                action.response = action.response or {}
                _tl(db, conversation, shipment, "TMS_ACTION_RECONCILED",
                    f"{action_type} confirmed via shipment read",
                    {"key": action.idempotency_key[:8]})
                db.commit()
                _sync_shipment_after(db, conversation, shipment, action_type,
                                     payload, action.response or {})
                db.commit()
                return action, (action.response or {})
            time.sleep(0.8)
        # loop continues -> tries the write again with the same key (TMS dedups)
        log.warning("action_retry_same_key type=%s awb=%s key=%s",
                    action_type, shipment.awb, key[:8])
    # retries exhausted: leave as uncertain (not 'succeeded') and surface the error
    action.status = "uncertain"
    action.last_error = f"max attempts ({max_total_attempts}) exhausted"
    _tl(db, conversation, shipment, "TMS_ACTION_FAILED",
        f"{action_type} still unconfirmed after {attempts} attempts; left for reconcile",
        {"key": action.idempotency_key[:8]})
    db.commit()
    raise ActionError("TMS write could not be confirmed", code="UNCONFIRMED")


def _safe_response(action_type: str, resp: dict) -> dict:
    """Keep only the essentials; strip customer PII from stored responses."""
    keep = {}
    if not isinstance(resp, dict):
        return keep
    for k in ("status", "next_attempt", "payment_mode", "opted_out", "payment_link"):
        if k in resp:
            keep[k] = resp[k]
    addr = resp.get("address")
    if isinstance(addr, dict):
        keep["address"] = {k: masking.mask_address(str(v)) if k == "line1" else v
                           for k, v in addr.items()}
    return keep


def _sync_shipment_after(db: Session, conversation: models.Conversation,
                         shipment: models.Shipment, action_type: str,
                         payload: dict, response: dict):
    """Reflect the confirmed TMS state onto our shipment row."""
    if action_type == "reattempt":
        na = response.get("next_attempt") or payload
        shipment.next_attempt_date = str(na.get("date", ""))
        shipment.next_attempt_slot = str(na.get("slot", ""))
        shipment.status = response.get("status", "REATTEMPT_SCHEDULED")
    elif action_type == "address":
        addr = response.get("address") or {}
        if payload.get("line1"):
            shipment.addr_line1 = payload["line1"]
        if payload.get("landmark"):
            shipment.addr_landmark = payload["landmark"]
        if payload.get("pincode"):
            shipment.addr_pincode = payload["pincode"]
        if addr.get("city"):
            shipment.addr_city = addr["city"]
    elif action_type == "prepaid":
        shipment.payment_mode = str(response.get("payment_mode", "PREPAID_PENDING"))
        shipment.payment_link = str(response.get("payment_link", ""))
    elif action_type == "rto":
        shipment.status = response.get("status", "RTO_CONFIRMED")
    elif action_type == "opt_out":
        shipment.opted_out = True
        conversation.opted_out = True


def _tl(db: Session, conversation: models.Conversation, shipment: models.Shipment,
        event: str, detail: str, data: dict | None = None):
    _add_timeline(db, conversation.tenant_id, shipment.id, conversation.id, event,
                  detail, data or {})


def add_timeline(db: Session, tenant_id: str, shipment_id: str,
                 conversation_id: str | None, event: str, detail: str,
                 data: dict | None = None):
    return _add_timeline(db, tenant_id, shipment_id, conversation_id, event,
                         detail, data or {})


def _add_timeline(db: Session, tenant_id: str, shipment_id: str, conversation_id: str | None,
                  event: str, detail: str, data: dict):
    db.add(models.TimelineEvent(
        tenant_id=tenant_id, shipment_id=shipment_id,
        conversation_id=conversation_id or None, event=event,
        detail=masking.mask_text_for_log(detail), data=data or {}))


def reconcile_pending_actions(db: Session, tenant_id: str,
                              client: TmsClient | None) -> int:
    """Reconcile or retry uncertain/pending actions left after crashes/restarts."""
    if client is None:
        return 0
    rows = db.execute(
        select(models.ActionExecution).where(
            models.ActionExecution.tenant_id == tenant_id,
            models.ActionExecution.status.in_(["uncertain", "pending"]),
        ).limit(20)
    ).scalars().all()
    fixed = 0
    for act in rows:
        conv = db.get(models.Conversation, act.conversation_id)
        shp = db.get(models.Shipment, act.shipment_id)
        if conv is None or shp is None:
            continue
        try:
            execute_action(db, client, conv, shp, act.action_type, act.payload or {},
                           max_reconcile_rounds=1)
            fixed += 1
        except ActionError:
            pass
    return fixed
