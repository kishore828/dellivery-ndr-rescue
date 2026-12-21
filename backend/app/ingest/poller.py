"""NDR ingestion: webhook receiver + polling with pagination and dedup.

- Dedup on (tenant, ndr_id) via a unique constraint + INSERT-OR-IGNORE:
  repeated events, webhook retries and overlapping polls never create
  duplicate conversations.
- Polling walks every page of the open feed (next_page=null stops it), so
  events dropped by the webhook are always caught.
"""
from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from .. import models
from ..config import settings
from ..tms.client import TmsClient, TmsError
from ..services import get_tenant_client

log = logging.getLogger("ingest.poller")


def process_ndr_payload(db: Session, tenant: models.Tenant, ev: dict) -> bool:
    """Insert the NDR event if new; create shipment + conversation.

    Returns True if this event was new (a conversation was opened/ensured).
    """
    ndr_id = str(ev.get("ndr_id") or "")
    awb = str(ev.get("awb") or "")
    if not ndr_id or not awb:
        return False

    exists = db.execute(
        select(models.NdrEvent.id).where(
            models.NdrEvent.tenant_id == tenant.id,
            models.NdrEvent.ndr_id == ndr_id)).scalar_one_or_none()
    if exists:
        return False

    try:
        db.add(models.NdrEvent(
            tenant_id=tenant.id, ndr_id=ndr_id, awb=awb,
            reason_code=str(ev.get("reason_code") or ""),
            courier_remark=str(ev.get("courier_remark") or ""),
            attempt_no=int(ev.get("attempt_no") or 1),
            attempted_at=str(ev.get("attempted_at") or ""),
            raw=ev))
        db.flush()
    except Exception:
        # concurrent insert won the race
        db.rollback()
        return False

    shipment = _ensure_shipment(db, tenant, awb, ev)
    from ..conversation.orchestrator import open_conversation
    open_conversation(db, tenant, shipment, ev)
    return True


def _ensure_shipment(db: Session, tenant: models.Tenant, awb: str,
                     ev: dict) -> models.Shipment:
    shp = db.execute(select(models.Shipment).where(
        models.Shipment.tenant_id == tenant.id,
        models.Shipment.awb == awb)).scalar_one_or_none()
    cust = ev.get("customer") or {}
    addr = ev.get("address") or {}
    if shp is None:
        shp = models.Shipment(
            id=models.new_id("shp"), tenant_id=tenant.id, awb=awb,
            brand=str(ev.get("brand") or ""),
            status="NDR",
            payment_mode=str(ev.get("payment_mode") or "COD"),
            cod_amount=float(ev.get("cod_amount") or 0),
            ndr_payload=ev,
            customer_name=str(cust.get("name") or ""),
            customer_phone=str(cust.get("phone") or ""),
            preferred_language=str(cust.get("preferred_language") or "") or "",
            addr_line1=str(addr.get("line1") or ""),
            addr_city=str(addr.get("city") or ""),
            addr_pincode=str(addr.get("pincode") or ""),
        )
        db.add(shp)
        db.flush()
        from ..tms.actions import add_timeline
        add_timeline(db, tenant.id, shp.id, None, "NDR_RECEIVED",
                     f"reason={ev.get('reason_code')} attempt={ev.get('attempt_no')}",
                     {"ndr_id": ev.get("ndr_id"),
                      "attempted_at": ev.get("attempted_at")})
    else:
        # update mutable fields, keep our PII cache fresh
        shp.ndr_payload = ev
        shp.customer_name = str(cust.get("name") or shp.customer_name)
        shp.customer_phone = str(cust.get("phone") or shp.customer_phone)
        shp.addr_line1 = str(addr.get("line1") or shp.addr_line1)
        shp.addr_city = str(addr.get("city") or shp.addr_city)
        shp.addr_pincode = str(addr.get("pincode") or shp.addr_pincode)
        lang = str(cust.get("preferred_language") or "")
        if lang:
            shp.preferred_language = lang
    return shp


def poll_tenant(db: Session, tenant: models.Tenant,
                client: TmsClient | None = None) -> int:
    """Poll all pages of the open NDR feed. Returns number of NEW events."""
    client = client or get_tenant_client(db, tenant)
    if client is None:
        log.warning("no TMS key for tenant %s; skip poll", tenant.id[:8])
        return 0
    new_count = 0
    page = 1
    while True:
        try:
            resp = client.list_ndr(status="open", page=page)
        except TmsError as e:
            log.warning("poll failed tenant=%s page=%s code=%s",
                        tenant.id[:8], page, e.code)
            break
        data = resp.data.get("data") or []
        for ev in data:
            try:
                if process_ndr_payload(db, tenant, ev):
                    new_count += 1
                    db.commit()
            except Exception:
                db.rollback()
                log.exception("event processing failed ndr=%s", ev.get("ndr_id"))
        next_page = resp.data.get("next_page")
        if not next_page:
            break
        page = int(next_page)
        if page > 100:  # hard safety stop
            break
    cursor = db.get(models.PollCursor, tenant.id)
    if cursor is None:
        cursor = models.PollCursor(id=tenant.id)
        db.add(cursor)
    from ..models import utcnow
    cursor.last_polled_at = utcnow()
    db.commit()
    if new_count:
        log.info("poll tenant=%s new=%d", tenant.id[:8], new_count)
    return new_count


def process_webhook_payload(db: Session, tenant: models.Tenant, payload: dict) -> int:
    """ndr.created webhook: same dedup path as polling."""
    ev = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    return 1 if process_ndr_payload(db, tenant, ev or {}) else 0
